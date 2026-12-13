#!/usr/bin/env python3
"""A compact MCP server for a local ComfyUI instance.

Typical use
-----------
1. ``status`` - is ComfyUI up, and what GPU, queue and models does it have?
2. ``text_to_image`` - one call for a generation from a prompt. It fills a workflow
   template from the ``templates`` folder (one small JSON file per model setup).
3. Anything else (img2img, ControlNet, Flux, video, ...): ``upload_image`` the
   inputs, ``search_nodes`` + ``get_node_info`` to learn the node inputs, then
   ``queue_prompt`` a workflow in ComfyUI's API format.

Configuration (environment variables)
-------------------------------------
COMFYUI_URL           Base URL of ComfyUI's HTTP API (default http://127.0.0.1:8188).
COMFYUI_HTTP_TIMEOUT  Timeout of a single HTTP call in seconds (default 30).
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import importlib.metadata
import json
import mimetypes
import os
import random
import re
import time
import tomllib
import uuid
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
import httpx2 as httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from PIL import Image as PILImage, ImageOps, UnidentifiedImageError
from pydantic import BeforeValidator, Field

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("COMFYUI_HTTP_TIMEOUT", "30"))
CHARACTER_LIMIT = 25_000  # longest JSON payload returned in a text block
NODE_CACHE_TTL = 600.0  # seconds to reuse the multi-MB /object_info response
MAX_OPTIONS = 60  # combo options listed before the rest are only counted
MAX_RESULT_IMAGES = 4  # images attached to one workflow result
POLL_INTERVAL = 1.0  # seconds between history polls
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".avif"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"}
KEY_MODEL_FOLDERS = ("checkpoints", "diffusion_models", "text_encoders", "loras", "vae", "upscale_models")
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
CLIENT_ID = uuid.uuid4().hex
SERVER_NAME = "comfyui-mcp"  # also the tool prefix in MCP clients, e.g. comfyui-mcp_status
PROJECT_FILE = Path(__file__).parents[1] / "pyproject.toml"  # the only place the version is written; exists only in a checkout
TEMPLATE_DIR = Path(__file__).with_name("templates")  # text_to_image workflows, one JSON file per model setup
PLACEHOLDER = re.compile(r"\{\{(\w+)(?:\|([^}]*))?\}\}")  # {{name}} or {{name|default}}
# Loader inputs and template placeholders that name a model file, mapped to their model folder.
MODEL_INPUTS = {"ckpt_name": "checkpoints", "unet_name": "diffusion_models", "clip_name": "text_encoders",
                "vae_name": "vae", "lora_name": "loras"}
MODEL_PLACEHOLDERS = {"checkpoint": "checkpoints", "diffusion_model": "diffusion_models",
                       "text_encoder": "text_encoders", "vae": "vae", "lora": "loras"}

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

if httpx.URL(COMFYUI_URL).scheme not in ("http", "https"):
    raise SystemExit(f"COMFYUI_URL must be an http(s) URL, got {COMFYUI_URL!r}")

# No keep-alive: each call opens a fresh loopback connection, so the client never
# depends on the event loop it was created under.
_http = httpx.AsyncClient(timeout=HTTP_TIMEOUT, limits=httpx.Limits(max_keepalive_connections=0))
_nodes: dict[str, dict[str, Any]] = {}
_nodes_fetched_at = 0.0
_dirs: dict[str, str] | None = None
_state_lock = asyncio.Lock()


# --------------------------------------------------------------------------- HTTP


async def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    """One ComfyUI call; network failures become messages the model can act on."""
    try:
        return await _http.request(method, COMFYUI_URL + path, **kwargs)
    except httpx.TimeoutException as exc:
        raise ToolError(
            f"ComfyUI did not answer {method} {path} within {HTTP_TIMEOUT:g}s. It may be busy or frozen; "
            "retry later or raise COMFYUI_HTTP_TIMEOUT."
        ) from exc
    except httpx.HTTPError as exc:
        raise ToolError(
            f"Cannot reach ComfyUI at {COMFYUI_URL} ({exc!r}). Start ComfyUI, "
            "or point the COMFYUI_URL environment variable at its address."
        ) from exc


async def _get(path: str) -> Any:
    response = await _request("GET", path)
    if response.status_code != 200:
        raise ToolError(f"ComfyUI answered HTTP {response.status_code} to GET {path}: {response.text[:300]}")
    return response.json()


async def _post(path: str, payload: dict[str, Any]) -> None:
    response = await _request("POST", path, json=payload)
    if response.status_code != 200:
        raise ToolError(f"ComfyUI answered HTTP {response.status_code} to POST {path}: {response.text[:300]}")


async def _fetch_nodes(refresh: bool = False) -> dict[str, dict[str, Any]]:
    """/object_info for every node, cached because the payload is several MB."""
    global _nodes, _nodes_fetched_at
    async with _state_lock:
        if refresh or not _nodes or time.monotonic() - _nodes_fetched_at > NODE_CACHE_TTL:
            _nodes = await _get("/object_info")
            _nodes_fetched_at = time.monotonic()
        return _nodes


async def _get_dirs() -> dict[str, str]:
    """Input, output and temp folders, as far as ComfyUI's start arguments reveal them."""
    global _dirs
    async with _state_lock:
        if _dirs is None:
            argv = (await _get("/system_stats")).get("system", {}).get("argv", [])
            found: dict[str, str] = {}
            for flag, key in (("--base-directory", "base"), ("--output-directory", "output"),
                              ("--input-directory", "input"), ("--temp-directory", "temp")):
                if flag in argv:
                    found[key] = argv[argv.index(flag) + 1]
            _dirs = {kind: found.get(kind) or os.path.join(found["base"], kind)
                     for kind in ("input", "output", "temp") if kind in found or "base" in found}
        return _dirs


def _local_path(item: dict[str, Any], dirs: dict[str, str]) -> str | None:
    root = dirs.get(item.get("folder", "output"))
    return os.path.join(root, item.get("subfolder") or "", item["filename"]) if root else None


def _media_kind(item: dict[str, Any]) -> str:
    kind = item.get("format") or (item.get("metadata") or {}).get("kind")
    if kind in ("image", "video", "audio"):
        return kind
    suffix = os.path.splitext(item.get("filename", ""))[1].lower()
    for name, suffixes in (("image", IMAGE_SUFFIXES), ("video", VIDEO_SUFFIXES), ("audio", AUDIO_SUFFIXES)):
        if suffix in suffixes:
            return name
    return "file"


# ----------------------------------------------------------------------- helpers


def _json_text(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _object_from_json(value: Any) -> Any:
    """Accept a JSON string where an object is expected (models sometimes stringify nested objects)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError("must be a JSON object, not a string") from exc
    return value


def _check_workflow(workflow: dict[str, Any]) -> None:
    if not workflow:
        raise ToolError('workflow is empty. Expected {"<node_id>": {"class_type": "...", "inputs": {...}}}.')
    problems = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str):
            problems.append(f'node {node_id!r} must be an object with a "class_type" string')
        elif "inputs" in node and not isinstance(node["inputs"], dict):
            problems.append(f'node {node_id!r}: "inputs" must be an object')
    if problems:
        raise ToolError('Invalid workflow (API format is {"<id>": {"class_type": "...", "inputs": {...}}}):\n- '
                        + "\n- ".join(problems[:8]))


def _describe_input(spec: list[Any]) -> dict[str, Any]:
    """One ComfyUI input definition (a [type, options] pair) in a compact form."""
    kind = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if kind == "COMFY_DYNAMICCOMBO_V3":
        options = [(option["key"], _describe_sections(option.get("inputs")))
                   for option in opts.get("options") or [] if isinstance(option, dict) and option.get("key")]
        out = {"type": kind, "options": [key for key, _ in options],
               "option_inputs": {key: extra for key, extra in options if extra}}
    elif kind == "COMFY_AUTOGROW_V3":
        template = opts.get("template") or {}
        out = {"type": kind, "fields": _describe_sections(template.get("input"))}
        out |= {key: template[key] for key in ("prefix", "names", "min", "max") if key in template}
    elif isinstance(kind, list) or kind == "COMBO":
        options = kind if isinstance(kind, list) else opts.get("options") or []
        out = {"type": "COMBO", "options": options[:MAX_OPTIONS]}
        if len(options) > MAX_OPTIONS:
            out |= {"options_total": len(options), "options_truncated": True}
        if opts.get("multiselect"):
            out["multiselect"] = True
    elif isinstance(kind, str) and kind.startswith("COMFY_"):
        out = {"type": kind, **{key: opts[key] for key in ("options", "template") if key in opts}}
    else:
        out = {"type": kind}
    out |= {key: opts[key] for key in ("default", "min", "max", "step") if opts.get(key) is not None}
    if opts.get("tooltip"):
        out["tooltip"] = opts["tooltip"]
    for flag, name in (("forceInput", "force_input"), ("multiline", "multiline")):
        if opts.get(flag):
            out[name] = True
    for flag, upload in (("image_upload", "image"), ("audio_upload", "audio"),
                         ("video_upload", "video"), ("file_upload", "file")):
        if opts.get(flag):
            out["upload"] = upload
            break
    return out


def _describe_sections(inputs: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """{"required": {...}, "optional": {...}} of a node, with every input passed through _describe_input."""
    return {section: {name: _describe_input(spec) for name, spec in (inputs or {}).get(section, {}).items() if isinstance(spec, list)}
            for section in ("required", "optional") if (inputs or {}).get(section)}


def _trim(value: Any) -> None:
    """Drop tooltips and shrink long option lists, at any depth."""
    if isinstance(value, dict):
        value.pop("tooltip", None)
        if value.get("options_truncated"):
            value["options"] = value["options"][:10]
        for nested in value.values():
            _trim(nested)


def _format_node_errors(node_errors: dict[str, Any] | None, workflow: dict[str, Any] | None = None) -> str:
    lines = []
    for node_id, error in (node_errors or {}).items():
        class_type = error.get("class_type") or (workflow or {}).get(node_id, {}).get("class_type") or ""
        for item in error.get("errors") or []:
            info = item.get("extra_info") or {}
            detail = str(item.get("details") or info.get("input_name") or "")[:300]
            lines.append(f"node {node_id} ({class_type}): {item.get('message', 'invalid input')}" + (f" -- {detail}" if detail else ""))
    for node_id, node in (workflow or {}).items():  # ComfyUI only names an unknown node in its top-level message
        if isinstance(node, dict) and isinstance(node.get("class_type"), str) and _nodes and node["class_type"] not in _nodes:
            close = difflib.get_close_matches(node["class_type"], _nodes, n=3, cutoff=0.6)
            lines.append(f"node {node_id}: unknown type {node['class_type']!r}"
                         + (f" - did you mean {', '.join(close)}?" if close else " - use search_nodes"))
    return "\n".join(f"- {line}" for line in lines) or "- no details reported"


def _page(names: list[str], offset: int, limit: int) -> dict[str, Any]:
    """A window of a name list that fits in CHARACTER_LIMIT, with paging metadata."""
    page = names[offset:offset + limit]
    while page and len(json.dumps(page)) > CHARACTER_LIMIT:
        page = page[: len(page) // 2]
    end = offset + len(page)
    more = end < len(names)
    return {"total": len(names), "offset": offset, "count": len(page), "has_more": more,
            "next_offset": end if more else None, "models": page}


async def _submit(workflow: dict[str, Any]) -> tuple[str, list[str]]:
    """POST /prompt; returns the prompt id plus warnings about nodes ComfyUI skipped."""
    response = await _request("POST", "/prompt", json={"prompt": workflow, "client_id": CLIENT_ID})
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code == 400:
        await _fetch_nodes()  # lets _format_node_errors suggest similar node types
        message = (body.get("error") or {}).get("message", "invalid prompt")
        raise ToolError(f"ComfyUI rejected the workflow ({message}). Check these nodes with get_node_info:\n"
                        + _format_node_errors(body.get("node_errors"), workflow))
    if response.status_code != 200 or "prompt_id" not in body:
        raise ToolError(f"ComfyUI answered HTTP {response.status_code} to POST /prompt: {response.text[:400]}")
    warnings = []
    if body.get("node_errors"):  # a 200 can still carry nodes that failed validation and were skipped
        warnings = ["ComfyUI skipped these nodes because they failed validation:\n"
                    + _format_node_errors(body["node_errors"], workflow)]
    return body["prompt_id"], warnings


def _collect_outputs(entry: dict[str, Any], dirs: dict[str, str]) -> dict[str, list[Any]]:
    """Files and texts a finished history entry produced, flattened across its nodes."""
    files: list[dict[str, Any]] = []
    texts: list[str] = []
    for node_id, out in (entry.get("outputs") or {}).items():
        if not isinstance(out, dict):
            continue
        for value in out.values():
            if not isinstance(value, list):
                continue
            for item in value:
                if isinstance(item, dict) and isinstance(item.get("filename"), str):
                    record = {"node_id": node_id, "kind": _media_kind(item), "filename": item["filename"],
                              "subfolder": item.get("subfolder") or "", "folder": item.get("type") or "output"}
                    if path := _local_path(record, dirs):
                        record["path"] = path
                    files.append(record)
                elif isinstance(item, str):
                    texts.append(item[:2000])
    return {"files": files, "texts": texts}


def _outcome(entry: dict[str, Any], dirs: dict[str, str]) -> dict[str, Any]:
    """A finished history entry as {"status", "failure", "files", "texts"}."""
    failure = None
    for message in (entry.get("status") or {}).get("messages") or []:
        if not isinstance(message, list) or len(message) < 2:
            continue
        kind, data = message[0], message[1]
        if kind == "execution_error":
            failure = {"status": "error", "node_id": data.get("node_id"), "node_type": data.get("node_type"),
                       "exception": data.get("exception_type"),
                       "message": str(data.get("exception_message", "")).strip()[:600]}
        elif kind == "execution_interrupted":
            failure = {"status": "interrupted", "node_id": data.get("node_id"), "node_type": data.get("node_type")}
    return {"status": failure["status"] if failure else "success", "failure": failure, **_collect_outputs(entry, dirs)}


async def _wait_for(prompt_id: str, timeout: float) -> dict[str, Any]:
    """Poll history and queue until the prompt finishes, the timeout passes, or it vanishes."""
    deadline = time.monotonic() + timeout
    dirs = await _get_dirs()
    seen_in_queue = False
    while True:
        history, queue = await asyncio.gather(_get(f"/history/{prompt_id}"), _get("/queue"))
        if entry := history.get(prompt_id):
            return _outcome(entry, dirs)
        queued = [item[1] for item in queue.get("queue_running", [])] + [item[1] for item in queue.get("queue_pending", [])]
        if prompt_id not in queued:
            if seen_in_queue:
                return {"status": "cancelled", "failure": None, "files": [], "texts": []}
            raise ToolError(f"Unknown prompt_id {prompt_id!r}: it is neither queued nor in the history.")
        seen_in_queue = True
        if time.monotonic() >= deadline:
            return {"status": "running" if queued[0] == prompt_id else "pending", "failure": None,
                    "files": [], "texts": [], "queue_position": queued.index(prompt_id)}
        await anyio.sleep(POLL_INTERVAL)


async def _load_image(filename: str, subfolder: str, folder: str, max_size: int) -> tuple[ImageContent, int, int]:
    """Fetch a file through /view and downscale it to an image block."""
    response = await _request("GET", "/view", params={"filename": filename, "subfolder": subfolder, "type": folder})
    if response.status_code != 200:
        raise ToolError(f"ComfyUI has no file named {filename!r} in its {folder!r} folder (HTTP {response.status_code}). "
                        "Take file names from the outputs of queue_prompt or wait_prompt.")
    try:
        with PILImage.open(BytesIO(response.content)) as source:
            image = ImageOps.exif_transpose(source)
            image.load()
            width, height = image.size
            alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
            image = image.convert("RGBA" if alpha else "RGB")
            image.thumbnail((max_size, max_size))
            buffer = BytesIO()
            image.save(buffer, "PNG" if alpha else "JPEG", quality=90)
    except (UnidentifiedImageError, PILImage.DecompressionBombError, OSError, ValueError) as exc:
        raise ToolError(f"{filename!r} is not an image this server can decode (videos and audio cannot be viewed): {exc!r}") from exc
    mime = "image/png" if alpha else "image/jpeg"
    return ImageContent(type="image", data=base64.b64encode(buffer.getvalue()).decode("ascii"), mime_type=mime), width, height


async def _finish(prompt_id: str, outcome: dict[str, Any] | None, started: float, with_images: bool,
                  warnings: list[str], extra: dict[str, Any] | None = None) -> CallToolResult:
    """Turn a submission (and, if waited for, its outcome) into the result the model reads."""
    payload: dict[str, Any] = {"prompt_id": prompt_id, **(extra or {})}
    if outcome is None:
        payload["status"] = "queued"
        payload["note"] = "Not waited for. Call wait_prompt with this prompt_id to collect the result."
    else:
        payload |= {"status": outcome["status"], "elapsed_s": round(time.monotonic() - started, 1)}
        if outcome["status"] == "error":
            failure = outcome["failure"]
            raise ToolError(f"Workflow {prompt_id} failed in node {failure['node_id']} ({failure['node_type']}, "
                            f"{failure['exception']}): {failure['message']}")
        if outcome["files"]:
            payload["outputs"] = outcome["files"]
        if outcome["texts"]:
            payload["texts"] = outcome["texts"]
        if outcome["status"] == "interrupted":
            payload["note"] = f"Generation was interrupted in node {outcome['failure']['node_id']}."
        elif outcome["status"] == "cancelled":
            payload["note"] = "The job was removed from the queue before it finished."
        elif outcome["status"] in ("running", "pending"):
            payload["note"] = (f"Still {outcome['status']} (queue position {outcome['queue_position']}) after "
                               f"{payload['elapsed_s']}s. Call wait_prompt with this prompt_id to keep waiting.")
    if warnings:
        payload["warnings"] = warnings
    content: list[Any] = [TextContent(type="text", text=_json_text(payload))]
    if with_images and outcome:
        images = [item for item in outcome["files"] if item["kind"] == "image"]
        for record in images[:MAX_RESULT_IMAGES]:
            try:
                content.append((await _load_image(record["filename"], record["subfolder"], record["folder"], 1024))[0])
            except ToolError as exc:  # one unreadable file must not hide the rest of the result
                payload["warnings"] = payload.get("warnings", []) + [str(exc)]
        if len(images) > MAX_RESULT_IMAGES:
            payload["warnings"] = payload.get("warnings", []) + [f"Only the first {MAX_RESULT_IMAGES} images were attached; use get_image for the others."]
        content[0] = TextContent(type="text", text=_json_text(payload))
    return CallToolResult(content=content)


def _version() -> str:
    """Version of the installed package, or of pyproject.toml when run straight from the checkout."""
    try:
        return importlib.metadata.version(SERVER_NAME)
    except importlib.metadata.PackageNotFoundError:
        try:
            with PROJECT_FILE.open("rb") as file:
                return tomllib.load(file)["project"]["version"]
        except (OSError, KeyError, TypeError):
            return "unknown"


async def _model_files(folder: str) -> list[str]:
    response = await _request("GET", f"/models/{folder}")
    return response.json() if response.status_code == 200 else []


async def _missing_models(workflow: dict[str, Any]) -> list[str]:
    """Model files that known loader inputs name but ComfyUI lacks, as "folder/file"."""
    needed: dict[str, set[str]] = {}
    for node in workflow.values():
        for input_name, folder in MODEL_INPUTS.items():
            if isinstance(node.get("inputs", {}).get(input_name), str):
                needed.setdefault(folder, set()).add(node["inputs"][input_name])
    missing = []
    for folder, names in needed.items():
        missing += [f"{folder}/{name}" for name in sorted(names - set(await _model_files(folder)))]
    return missing


def _resolve(match: re.Match[str], values: dict[str, Any]) -> Any:
    """Value of one placeholder: the caller's value, else the template default, typed when it is valid JSON."""
    name, default = match.group(1), match.group(2)
    if name not in values:
        if default is None:
            raise ValueError(name)
        try:
            values[name] = json.loads(default)
        except ValueError:
            values[name] = default
    return values[name]


def _fill(value: Any, values: dict[str, Any]) -> Any:
    """Replace {{name}} / {{name|default}} placeholders in a template's input values; `values` receives the defaults used."""
    if isinstance(value, dict):
        return {key: item if key.startswith("_") else _fill(item, values) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, values) for item in value]
    if isinstance(value, str):
        if match := PLACEHOLDER.fullmatch(value):  # a lone placeholder keeps the resolved type (ints stay ints)
            return _resolve(match, values)
        return PLACEHOLDER.sub(lambda match: str(_resolve(match, values)), value)
    return value


def _templates() -> dict[str, str]:
    """Available text_to_image templates by name, mapped to the "_description" they optionally carry."""
    found = {}
    for path in sorted(TEMPLATE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text("utf-8"))
            found[path.stem] = data.get("_description", "") if isinstance(data, dict) else "(not a workflow object)"
        except (OSError, ValueError):
            found[path.stem] = "(unreadable JSON)"
    return found


async def _load_template(name: str | None, values: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Fill a template from templates/; without a name, take the first one whose model files are all installed.

    Returns the template name, the workflow, and the values every placeholder resolved to.
    """
    paths = {path.stem: path for path in sorted(TEMPLATE_DIR.glob("*.json"))}
    if not paths:
        raise ToolError(f"No workflow templates found in {TEMPLATE_DIR}.")
    if name is not None and name not in paths:
        raise ToolError(f"There is no template named {name!r}. Available: {', '.join(paths)}.")
    report = []
    for candidate in [name] if name else list(paths):
        text = paths[candidate].read_text("utf-8")
        try:
            data = json.loads(text)
        except ValueError as exc:
            report.append(f"- {candidate}: unreadable template ({exc})")
            continue
        if not isinstance(data, dict):
            report.append(f"- {candidate}: not a workflow object")
            continue
        data.pop("_description", None)
        for key, folder in MODEL_PLACEHOLDERS.items():  # a bare model placeholder means "the first installed file"
            if f"{{{{{key}}}}}" in text and key not in values and (files := await _model_files(folder)):
                values[key] = files[0]
        filled = dict(values)
        try:
            workflow = _fill(data, filled)
        except ValueError as exc:
            report.append(f"- {candidate}: nothing is installed in the '{MODEL_PLACEHOLDERS.get(str(exc), exc)}' folder")
            continue
        missing = await _missing_models(workflow)
        if missing:
            report.append(f"- {candidate}: missing {', '.join(missing)}")
            continue
        return candidate, workflow, filled
    raise ToolError("No template matches the installed models:\n" + "\n".join(report)
                    + f"\nInstall the listed model files, add a workflow of your own to {TEMPLATE_DIR}, or build one "
                    "with search_nodes + get_node_info and queue_prompt.")


# ------------------------------------------------------------------------- tools

mcp = MCPServer(
    SERVER_NAME,
    version=_version(),
    instructions=(
        f"ComfyUI (a node-based image/video generator) is expected at {COMFYUI_URL}; call its `status` tool first.\n"
        "- Text to image: one call to `text_to_image`. It fills a workflow template from the server's templates folder "
        "(status lists them, e.g. sd_checkpoint, z_image_turbo); each template is a plain API-format workflow.\n"
        "- Anything else (img2img, ControlNet, Flux, video, ...): `upload_image` local inputs, learn node inputs with "
        "`search_nodes` + `get_node_info`, then `queue_prompt` a workflow in API format: "
        '{"<id>": {"class_type": "...", "inputs": {...}}} where a link is [source_id, output_index]. '
        "Model names come from `list_models`.\n"
        "- `queue_prompt` waits for the job and attaches generated images; `cancel` stops a run and `get_image` re-opens an output. "
        "Outputs also carry a local `path` when ComfyUI runs on this machine, which your file-reading tool can open."
    ),
)


@mcp.tool(annotations=READ_ONLY)
async def status() -> dict[str, Any]:
    """Check that ComfyUI is reachable and summarise it: version, GPU and VRAM, queue, folders, installed models.

    Call this first: it fails with a clear message when ComfyUI is not running, and lists the installed
    models and the templates that text_to_image can use.
    """
    stats, queue, folders = await asyncio.gather(_get("/system_stats"), _get("/queue"), _get("/models"))
    system = stats.get("system", {})
    counts: dict[str, int] = {}
    checkpoints: list[str] = []
    for folder in (name for name in KEY_MODEL_FOLDERS if name in folders):
        files = await _get(f"/models/{folder}")
        counts[folder] = len(files)
        if folder == "checkpoints":
            checkpoints = files[:20]

    def gigs(value: float) -> float:
        return round(value / 2**30, 1)

    return {
        "url": COMFYUI_URL,
        "version": system.get("comfyui_version"),
        "devices": [{"name": device.get("name"), "vram_total_gb": gigs(device.get("vram_total", 0)),
                     "vram_free_gb": gigs(device.get("vram_free", 0))} for device in stats.get("devices", [])],
        "ram_free_gb": gigs(system.get("ram_free", 0)),
        "ram_total_gb": gigs(system.get("ram_total", 0)),
        "queue": {"running": [item[1] for item in queue.get("queue_running", [])],
                  "pending": [item[1] for item in queue.get("queue_pending", [])]},
        "folders": await _get_dirs(),
        "model_counts": counts,
        "checkpoints": checkpoints,
        "templates": _templates(),
    }


@mcp.tool(annotations=READ_ONLY)
async def list_models(
    folder: Annotated[str, Field(description='Model folder. Common: "checkpoints", "diffusion_models", "text_encoders", '
                                             '"vae", "loras", "embeddings", "upscale_models", "controlnet", "clip_vision".')] = "checkpoints",
    search: Annotated[str | None, Field(description="Case-insensitive substring to filter the file names.")] = None,
    offset: Annotated[int, Field(ge=0, description="Number of matches to skip (paging).")] = 0,
    limit: Annotated[int, Field(ge=1, le=500, description="Maximum number of file names to return.")] = 100,
) -> dict[str, Any]:
    """List the model files installed in a ComfyUI model folder.

    The names are exactly the values loader nodes expect, e.g. CheckpointLoaderSimple.ckpt_name or LoraLoader.lora_name.
    An unknown folder name returns the list of valid folders.
    """
    response = await _request("GET", f"/models/{folder}")
    if response.status_code == 404:
        raise ToolError(f"ComfyUI has no model folder named {folder!r}. Valid folders: {', '.join(await _get('/models'))}.")
    if response.status_code != 200:
        raise ToolError(f"ComfyUI answered HTTP {response.status_code} to GET /models/{folder}: {response.text[:300]}")
    names = response.json()
    if search:
        names = [name for name in names if search.lower() in name.lower()]
    return {"folder": folder, **_page(names, offset, limit)}


@mcp.tool(annotations=READ_ONLY)
async def search_nodes(
    query: Annotated[str, Field(description="Keywords matched against node type, display name, category, description and "
                                            "aliases, e.g. 'load image', 'ksampler', 'upscale'. All must match.", min_length=2)],
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum number of nodes to return.")] = 20,
    refresh: Annotated[bool, Field(description="Re-download the node list (after installing custom nodes).")] = False,
) -> dict[str, Any]:
    """Search the installed ComfyUI nodes by keyword to find a node's type (class_type).

    Returns compact matches with their output types; call get_node_info for the inputs of a node.
    """
    nodes = await _fetch_nodes(refresh)
    terms = query.lower().split()
    exact = query.lower()
    matches = []
    for name, info in nodes.items():
        haystack = " ".join([name, info.get("display_name") or "", info.get("category") or "",
                             info.get("description") or "", *(info.get("search_aliases") or [])]).lower()
        if all(term in haystack for term in terms):
            lowered = name.lower()
            rank = (0 if lowered == exact else 1 if lowered.startswith(exact)
                    else 2 if (info.get("display_name") or "").lower().startswith(exact)
                    else 3 if exact in lowered else 4)
            matches.append((rank, name, info))
    matches.sort(key=lambda match: (match[0], match[1]))
    results = []
    for _, name, info in matches[:limit]:
        summary = {"type": name, "display_name": info.get("display_name") or name, "category": info.get("category") or ""}
        if info.get("description"):
            summary["description"] = info["description"].strip()[:120]
        if info.get("output"):
            summary["outputs"] = info["output"]
        summary |= {flag: True for flag in ("output_node", "deprecated", "experimental") if info.get(flag)}
        results.append(summary)
    return {"query": query, "total": len(matches), "count": len(results), "nodes": results, "has_more": len(matches) > limit}


@mcp.tool(annotations=READ_ONLY)
async def get_node_info(
    node_type: Annotated[str, Field(description="Exact node type (class_type), e.g. 'KSampler'. Use search_nodes to find types.")],
) -> dict[str, Any]:
    """Describe one node - its inputs (types, defaults, ranges, options) and outputs - so you can wire it into a workflow.

    How to read `inputs`:
    - INT / FLOAT / STRING / BOOLEAN: literal values; default, min, max and step are shown when ComfyUI defines them.
    - COMBO: one of `options`. Model and file names are listed by list_models.
    - Anything else (MODEL, CLIP, VAE, LATENT, CONDITIONING, IMAGE, ...): a link to another node, written as
      [node_id, output_index], where the index is the position in that node's `outputs`.
    - `force_input: true` widgets must be linked rather than typed; `upload: image` widgets take a file from
      ComfyUI's input folder (see upload_image).
    - COMFY_DYNAMICCOMBO_V3: set the field to one of `options`, then supply that option's extra inputs
      (see `option_inputs`) under keys "<field>.<input>".
    A workflow only writes files when it contains an output node (`output_node: true`, e.g. SaveImage).
    """
    nodes = await _fetch_nodes()
    info = nodes.get(node_type)
    if not isinstance(info, dict):
        close = difflib.get_close_matches(node_type, nodes, n=5, cutoff=0.5)
        raise ToolError(f"Unknown node type {node_type!r}."
                        + (f" Did you mean: {', '.join(close)}?" if close else " Use search_nodes to find the type."))
    result = {"type": node_type, "display_name": info.get("display_name") or node_type,
              "description": (info.get("description") or "").strip(), "category": info.get("category") or "",
              "inputs": _describe_sections(info.get("input")),
              "outputs": [{"index": index, "name": name, "type": kind} for index, (kind, name) in enumerate(
                  zip(info.get("output") or [], info.get("output_name") or info.get("output") or [], strict=False))]}
    result |= {flag: True for flag in ("output_node", "deprecated", "experimental") if info.get(flag)}
    if len(_json_text(result)) > CHARACTER_LIMIT:
        _trim(result)
        result["note"] = "Description trimmed to fit; use the ComfyUI UI for the full options."
    return result


@mcp.tool(annotations=WRITES)
async def queue_prompt(
    workflow: Annotated[dict[str, Any], BeforeValidator(_object_from_json),
                        Field(description='Workflow in ComfyUI API format: {"<node_id>": {"class_type": "KSampler", '
                                          '"inputs": {"seed": 1, "model": ["1", 0]}, "_meta": {"title": "optional"}}}. '
                                          "A link is [source_node_id, output_index].")],
    wait: Annotated[bool, Field(description="Block until the workflow finishes (recommended), within `timeout` seconds.")] = True,
    timeout: Annotated[float, Field(gt=0, le=3600, description="Maximum seconds to wait when wait is true.")] = 300,
    return_images: Annotated[bool, Field(description="Attach the generated images to the result so you can look at them.")] = True,
) -> CallToolResult:
    """Queue a workflow on ComfyUI and, by default, wait for it and return its output files with the images attached.

    Build the workflow from get_node_info. ComfyUI validates it before queueing and the error lists every faulty node
    and input. For long jobs (e.g. video) pass wait=false and collect the result later with wait_prompt.
    """
    started = time.monotonic()
    _check_workflow(workflow)
    prompt_id, warnings = await _submit(workflow)
    outcome = await _wait_for(prompt_id, timeout) if wait else None
    return await _finish(prompt_id, outcome, started, wait and return_images, warnings)


@mcp.tool(annotations=READ_ONLY)
async def wait_prompt(
    prompt_id: Annotated[str, Field(description="Prompt id returned by queue_prompt.")],
    timeout: Annotated[float, Field(gt=0, le=3600, description="Maximum seconds to wait.")] = 300,
    return_images: Annotated[bool, Field(description="Attach the generated images to the result.")] = True,
) -> CallToolResult:
    """Wait for a queued workflow to finish and return its outputs - the same result queue_prompt gives with wait=true."""
    outcome = await _wait_for(prompt_id, timeout)
    return await _finish(prompt_id, outcome, time.monotonic(), return_images, [])


@mcp.tool(annotations=READ_ONLY)
async def get_image(
    filename: Annotated[str, Field(description="File name as reported in a workflow result, e.g. 'ComfyUI_00001_.png'.")],
    folder: Annotated[Literal["output", "temp", "input"], Field(description="ComfyUI folder that holds the file.")] = "output",
    subfolder: Annotated[str, Field(description="Subfolder inside that folder, if the result reported one.")] = "",
    max_size: Annotated[int, Field(ge=64, le=4096, description="Longest side in pixels; larger images are downscaled.")] = 1024,
) -> CallToolResult:
    """Fetch an image from ComfyUI (a generated output or an uploaded input) as image content you can look at.

    Only images are supported; videos and audio are reported by queue_prompt with their file paths instead.
    """
    image, width, height = await _load_image(filename, subfolder, folder, max_size)
    payload = {"filename": filename, "subfolder": subfolder, "folder": folder, "width": width, "height": height}
    if path := _local_path(payload, await _get_dirs()):
        payload["path"] = path
    return CallToolResult(content=[TextContent(type="text", text=_json_text(payload)), image])


@mcp.tool(annotations=WRITES)
async def upload_image(
    file_path: Annotated[str, Field(description="Path of a local image file.")],
    subfolder: Annotated[str, Field(description="Optional subfolder inside ComfyUI's input folder.")] = "",
    overwrite: Annotated[bool, Field(description="Replace an existing file of the same name instead of letting ComfyUI rename the upload.")] = False,
) -> dict[str, Any]:
    """Copy a local image into ComfyUI's input folder so a LoadImage node can use it (img2img, ControlNet, inpainting, ...).

    Returns the exact value for LoadImage.inputs.image.
    """
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise ToolError(f"No such file: {path}")
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        raise ToolError(f"{path.name} is not an image; expected one of {', '.join(sorted(IMAGE_SUFFIXES))}.")
    data = path.read_bytes()
    if len(data) > MAX_UPLOAD_BYTES:
        raise ToolError(f"{path.name} is {len(data) // 2**20} MB; ComfyUI accepts at most 100 MB per upload.")
    try:
        with PILImage.open(BytesIO(data)) as probe:
            width, height = probe.size
    except (UnidentifiedImageError, OSError) as exc:
        raise ToolError(f"{path.name} is not a readable image: {exc!r}") from exc
    response = await _request(
        "POST", "/upload/image",
        files={"image": (path.name, data, mimetypes.guess_type(path.name)[0] or "application/octet-stream")},
        data={"subfolder": subfolder, "overwrite": "true" if overwrite else "false", "type": "input"},
    )
    if response.status_code != 200:
        raise ToolError(f"ComfyUI answered HTTP {response.status_code} to the upload: {response.text[:300]}")
    info = response.json()
    name, subfolder = info.get("name") or path.name, info.get("subfolder") or ""
    value = f"{subfolder}/{name}" if subfolder else name
    return {"name": name, "subfolder": subfolder, "type": "input", "width": width, "height": height,
            "use_in_workflow": {"node": "LoadImage", "input": "image", "value": value}}


@mcp.tool(annotations=DESTRUCTIVE)
async def cancel(
    prompt_id: Annotated[str | None, Field(description="Prompt id to cancel. Omit it to interrupt the running job "
                                                        "AND drop every waiting job.")] = None,
) -> dict[str, Any]:
    """Cancel generation: stop a running job, drop waiting jobs, or both.

    - With prompt_id: interrupts that job if it is running, or removes it from the queue if it is still waiting.
    - Without prompt_id: interrupts the running job and clears the whole pending queue.
    Finished jobs are not affected.
    """
    queue = await _get("/queue")
    running = [item[1] for item in queue.get("queue_running", [])]
    pending = [item[1] for item in queue.get("queue_pending", [])]
    if prompt_id is None:
        if running:
            await _post("/interrupt", {})
        if pending:
            await _post("/queue", {"clear": True})
        return {"interrupted": running, "removed": pending}
    if prompt_id in running:
        await _post("/interrupt", {"prompt_id": prompt_id})
        return {"interrupted": [prompt_id], "removed": []}
    if prompt_id in pending:
        await _post("/queue", {"delete": [prompt_id]})
        return {"interrupted": [], "removed": [prompt_id]}
    raise ToolError(f"{prompt_id!r} is neither running nor pending, so there is nothing to cancel "
                    "(it already finished or never existed). Use status to see the queue.")


@mcp.tool(annotations=WRITES)
async def text_to_image(
    prompt: Annotated[str, Field(description="Positive prompt: what to generate.")],
    template: Annotated[str | None, Field(description="Workflow template by name (status lists them, e.g. 'sd_checkpoint' "
                                                        "or 'z_image_turbo'). Defaults to the first one whose model "
                                                        "files are all installed.")] = None,
    negative_prompt: Annotated[str, Field(description="What to avoid. Guidance-distilled models ignore it.")] = "",
    checkpoint: Annotated[str | None, Field(description='Checkpoint file for templates with a "{{checkpoint}}" placeholder; '
                                                        "defaults to the first installed checkpoint.")] = None,
    width: Annotated[int | None, Field(ge=16, le=16384, description="Image width in pixels. Defaults to the template's value "
                                                                     "(1024; SD1.5 prefers 512-768).")] = None,
    height: Annotated[int | None, Field(ge=16, le=16384, description="Image height in pixels. Defaults to the template's value.")] = None,
    steps: Annotated[int | None, Field(ge=1, le=100, description="Sampling steps. Defaults to the template's value.")] = None,
    cfg: Annotated[float | None, Field(ge=0, le=30, description="Classifier-free guidance scale. Defaults to the template's value.")] = None,
    seed: Annotated[int | None, Field(description="Random seed for reproducible results; random when omitted.")] = None,
    batch_size: Annotated[int | None, Field(ge=1, le=16, description="Number of images to generate. Defaults to 1.")] = None,
    filename_prefix: Annotated[str | None, Field(description="Output file prefix inside ComfyUI's output folder; '/' starts a "
                                                              "subfolder. Defaults to the template's value.")] = None,
    timeout: Annotated[float, Field(gt=0, le=3600, description="Maximum seconds to wait for the generation.")] = 300,
) -> CallToolResult:
    """Generate an image from a text prompt in one call and return it.

    Fills a workflow template (a plain API-format workflow from the templates folder beside this server, with
    {{prompt}}, {{width}}, {{steps|8}} ... placeholders), queues it, waits for it and attaches the images. Each
    template carries the sampler settings its model needs: sd_checkpoint for SD1.5 / SDXL / SD3 checkpoints,
    z_image_turbo for Z-Image Turbo. To support another model, save its API-format workflow there with a
    {{prompt}} placeholder. For image-to-image and anything else, compose a workflow with search_nodes,
    get_node_info and queue_prompt. The resolved settings (seed included) are returned so a result can be repeated.
    """
    started = time.monotonic()
    values = {"prompt": prompt, "negative_prompt": negative_prompt,
              "seed": random.randrange(2**32) if seed is None else seed}
    values |= {key: value for key, value in (("checkpoint", checkpoint), ("width", width), ("height", height),
                                              ("steps", steps), ("cfg", cfg), ("batch_size", batch_size),
                                              ("filename_prefix", filename_prefix)) if value is not None}
    name, workflow, settings = await _load_template(template, values)
    missing = [node["class_type"] for node in workflow.values() if node["class_type"] not in await _fetch_nodes()]
    if missing:
        raise ToolError(f"Template {name!r} uses nodes this ComfyUI lacks: {', '.join(missing)}. "
                        "Fix the template or compose the workflow with queue_prompt.")
    prompt_id, warnings = await _submit(workflow)
    outcome = await _wait_for(prompt_id, timeout)
    settings = {key: value for key, value in settings.items() if key not in ("prompt", "negative_prompt")}
    return await _finish(prompt_id, outcome, started, True, warnings, extra={"template": name, "settings": settings})


def main() -> None:
    """Entry point of the ``comfyui-mcp`` console script."""
    mcp.run()


if __name__ == "__main__":
    main()
