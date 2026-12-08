"""A small stand-in for ComfyUI's HTTP API so the MCP tools can be tested without a GPU.

It answers the routes the server uses with the same shapes as ComfyUI 0.46: a tiny
node catalogue, model folders, a queue whose jobs complete after a chosen number of
history polls, and PNG files served through /view.
"""

from __future__ import annotations

import io
import json
import posixpath
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from PIL import Image

DEFAULT_MODELS = {
    "checkpoints": ["dream.safetensors", "other.safetensors"],
    "diffusion_models": ["z_image_turbo_bf16.safetensors"],
    "text_encoders": ["qwen_3_4b.safetensors"],
    "vae": ["ae.safetensors"],
    "loras": ["detail.safetensors"],
    "embeddings": [],
}


def _choice(*options: Any) -> list[Any]:
    return [list(options), {}]


def _int(default: int, minimum: int = 0, maximum: int = 2**64, step: int = 1) -> list[Any]:
    return ["INT", {"default": default, "min": minimum, "max": maximum, "step": step}]


def _node(required: dict, output: list[str], optional: dict | None = None, **extra: Any) -> dict:
    return {"input": {"required": required, "optional": optional or {}}, "output": output, "output_name": output,
            "display_name": extra.pop("display_name", ""), "category": extra.pop("category", "test"),
            "description": extra.pop("description", ""), "search_aliases": extra.pop("search_aliases", []), **extra}


NODES: dict[str, dict] = {
    "CheckpointLoaderSimple": _node({"ckpt_name": _choice("dream.safetensors", "other.safetensors")},
                                    ["MODEL", "CLIP", "VAE"], display_name="Load Checkpoint",
                                    category="model/loaders", description="Loads a diffusion model checkpoint."),
    "UNETLoader": _node({"unet_name": _choice("z_image_turbo_bf16.safetensors"),
                         "weight_dtype": _choice("default", "fp8_e4m3fn")}, ["MODEL"]),
    "CLIPLoader": _node({"clip_name": _choice("qwen_3_4b.safetensors"),
                         "type": _choice("stable_diffusion", "lumina2")}, ["CLIP"],
                        optional={"device": _choice("default", "cpu")}),
    "VAELoader": _node({"vae_name": _choice("ae.safetensors")}, ["VAE"]),
    "ModelSamplingAuraFlow": _node({"model": ["MODEL", {"tooltip": "The diffusion model."}],
                                    "shift": ["FLOAT", {"default": 1.73, "min": 0.0, "max": 100.0, "step": 0.01}]}, ["MODEL"]),
    "CLIPTextEncode": _node({"text": ["STRING", {"multiline": True, "dynamicPrompts": True}],
                             "clip": ["CLIP", {"tooltip": "The CLIP model used for encoding the text."}]},
                            ["CONDITIONING"], search_aliases=["text", "prompt", "load image"]),
    "EmptyLatentImage": _node({"width": _int(512, 16, 16384, 8), "height": _int(512, 16, 16384, 8),
                               "batch_size": _int(1, 1, 4096)}, ["LATENT"],
                              description="Create a new batch of empty latent images."),
    "EmptySD3LatentImage": _node({"width": _int(1024, 16, 16384, 16), "height": _int(1024, 16, 16384, 16),
                                  "batch_size": _int(1, 1, 4096)}, ["LATENT"]),
    "KSampler": _node({"model": ["MODEL", {}], "seed": _int(0), "steps": _int(20, 1, 10000),
                       "cfg": ["FLOAT", {"default": 8.0, "min": 0.0, "max": 100.0, "step": 0.1}],
                       "sampler_name": _choice("euler", "dpmpp_2m", "res_multistep"),
                       "scheduler": _choice("normal", "karras", "simple"), "positive": ["CONDITIONING", {}],
                       "negative": ["CONDITIONING", {}], "latent_image": ["LATENT", {}],
                       "denoise": ["FLOAT", {"default": 1.0, "min": 0.0, "max": 1.0, "step": 0.01}]},
                      ["LATENT"], description="Denoises the latent image.", search_aliases=["sampler", "generate"]),
    "VAEDecode": _node({"samples": ["LATENT", {}], "vae": ["VAE", {}]}, ["IMAGE"]),
    "SaveImage": _node({"images": ["IMAGE", {}], "filename_prefix": ["STRING", {"default": "ComfyUI"}]},
                       ["IMAGE"], output_node=True),
    "SaveVideo": _node({"video": ["VIDEO", {}],
                        "format": ["COMFY_DYNAMICCOMBO_V3", {"options": [
                            {"key": "auto", "inputs": {"required": {}}},
                            {"key": "mp4", "inputs": {"required": {"bitrate": ["FLOAT", {"default": 1.0}]}}}]}]},
                       ["VIDEO"], output_node=True),
    "ShowText": _node({"text": ["STRING", {"forceInput": True, "multiline": False}]}, ["STRING"], output_node=True),
}


def png(color: tuple[int, int, int] = (180, 40, 40), size: tuple[int, int] = (64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


class FakeComfyUI:
    """An HTTP server on a free port, started in a daemon thread; the attributes below are its state."""

    def __init__(self) -> None:
        self.models = {folder: list(files) for folder, files in DEFAULT_MODELS.items()}
        self.files: dict[str, bytes] = {}
        self.running: list[str] = []
        self.pending: list[str] = []
        self.history: dict[str, dict] = {}
        self.prompts: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.finish_after = 0  # history polls before a queued job completes
        self.fail_with: str | None = None  # exception message for the next job
        self.batch = 1  # images each SaveImage node produces
        self._counter = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.state = self
        server.daemon_threads = True
        self.url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def reset(self) -> None:
        self.__init__()

    def validate(self, workflow: dict) -> dict | str:
        """Node errors like ComfyUI's, or "no outputs" when the graph has no output node."""
        if not any(n.get("class_type") in NODES and NODES[n["class_type"]].get("output_node") for n in workflow.values()):
            return "no outputs"
        errors = {}
        for node_id, node in workflow.items():
            spec = NODES.get(node.get("class_type"))
            problems = []
            if spec is None:
                problems.append({"type": "invalid_node", "message": "Cannot execute because node does not exist.",
                                 "extra_info": {}})
            else:
                problems += [{"type": "required_input_missing", "message": "Required input is missing",
                              "details": name, "extra_info": {"input_name": name}}
                             for name in spec["input"]["required"] if name not in node.get("inputs", {})]
            if problems:
                errors[node_id] = {"errors": problems, "class_type": node.get("class_type"), "dependent_outputs": []}
        changed = True
        while changed:  # like ComfyUI, a node fed by an invalid node is invalid too
            changed = False
            for node_id, node in workflow.items():
                fed_by_broken = any(isinstance(value, list) and len(value) == 2 and str(value[0]) in errors
                                    for value in node.get("inputs", {}).values())
                if node_id not in errors and fed_by_broken:
                    errors[node_id] = {"errors": [], "class_type": node.get("class_type"), "dependent_outputs": []}
                    changed = True
        return errors

    def enqueue(self, workflow: dict) -> str:
        prompt_id = uuid.uuid4().hex
        self.prompts.append(workflow)
        if self.finish_after > 0:
            (self.running if not self.running else self.pending).append(prompt_id)
        else:
            self.complete(prompt_id, workflow)
        return prompt_id

    def poll(self, prompt_id: str) -> None:
        if prompt_id in self.running or prompt_id in self.pending:
            self.finish_after -= 1
            if self.finish_after <= 0:
                self.complete(prompt_id, self.prompts[-1])

    def complete(self, prompt_id: str, workflow: dict) -> None:
        for queue in (self.running, self.pending):
            if prompt_id in queue:
                queue.remove(prompt_id)
        outputs: dict[str, dict] = {}
        for node_id, node in workflow.items():
            inputs = node.get("inputs", {})
            if node["class_type"] == "SaveImage":
                prefix = inputs.get("filename_prefix", "ComfyUI")
                subfolder, _, stem = prefix.rpartition("/")
                images = []
                for _ in range(self.batch):
                    self._counter += 1
                    filename = f"{stem}_{self._counter:05}_.png"
                    self.files[f"output/{subfolder}/{filename}".replace("//", "/")] = png()
                    images.append({"filename": filename, "subfolder": subfolder, "type": "output"})
                outputs[node_id] = {"images": images}
            elif node["class_type"] == "ShowText":
                outputs[node_id] = {"text": ["hello"]}
        messages = [["execution_start", {}]]
        status = "success"
        if self.fail_with:
            status = "error"
            first = next(iter(workflow))
            messages.append(["execution_error", {"node_id": first, "node_type": workflow[first]["class_type"],
                                                 "exception_type": "RuntimeError", "exception_message": self.fail_with}])
            self.fail_with = None
        self.history[prompt_id] = {"prompt": [0, prompt_id, workflow, {"client_id": ""}, []], "outputs": outputs,
                                   "status": {"status_str": status, "completed": True, "messages": messages}}

    def interrupt(self, prompt_id: str | None) -> None:
        for queued in (list(self.running) if prompt_id is None else [prompt_id]):
            if queued in self.running:
                self.running.remove(queued)
                self.history[queued] = {"prompt": [], "outputs": {},
                                        "status": {"status_str": "error", "completed": False,
                                                   "messages": [["execution_interrupted", {"node_id": "5", "node_type": "KSampler"}]]}}


class Handler(BaseHTTPRequestHandler):
    """The routes mcp_server.py uses, with ComfyUI's response shapes."""

    def log_message(self, *args: Any) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"))

    def do_GET(self) -> None:
        url = urlparse(self.path)
        path, query, state = url.path, parse_qs(url.query), self.server.state
        state.calls.append(("GET", path))
        if path == "/system_stats":
            self._json({"system": {"comfyui_version": "0.0.0-test", "ram_total": 2**34, "ram_free": 2**33,
                                   "argv": ["main.py", "--output-directory", "X:/comfy-out"]},
                        "devices": [{"name": "cuda:0 Test GPU", "vram_total": 2**33, "vram_free": 2**32}]})
        elif path == "/queue":
            self._json({"queue_running": [[0, i, {}, {}, []] for i in state.running],
                        "queue_pending": [[1, i, {}, {}, []] for i in state.pending]})
        elif path.startswith("/history/"):
            state.poll(path.rsplit("/", 1)[1])
            prompt_id = path.rsplit("/", 1)[1]
            self._json({prompt_id: state.history[prompt_id]} if prompt_id in state.history else {})
        elif path == "/models":
            self._json(list(state.models))
        elif path.startswith("/models/"):
            folder = path.split("/")[2]
            self._json(state.models[folder]) if folder in state.models else self._send(404)
        elif path == "/object_info":
            self._json(NODES)
        elif path.startswith("/object_info/"):
            name = path.split("/")[2]
            self._json({name: NODES[name]} if name in NODES else {})
        elif path == "/view":
            key = posixpath.normpath(f"{query.get('type', ['output'])[0]}/{query.get('subfolder', [''])[0]}/{query['filename'][0]}")
            self._send(200, state.files[key], "image/png") if key in state.files else self._send(404)
        else:
            self._send(404)

    def do_POST(self) -> None:
        state = self.server.state
        path = urlparse(self.path).path
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        state.calls.append(("POST", path))
        if path == "/prompt":
            workflow = json.loads(body)["prompt"]
            errors = state.validate(workflow)
            valid = {node_id: node for node_id, node in workflow.items() if node_id not in errors}
            if errors == "no outputs" or not any(n["class_type"] in NODES and NODES[n["class_type"]].get("output_node")
                                                 for n in valid.values()):
                kind = "prompt_no_outputs" if errors == "no outputs" else "prompt_outputs_failed_validation"
                self._json({"error": {"type": kind, "message": "Prompt has no outputs" if kind == "prompt_no_outputs"
                                     else "Prompt outputs failed validation"}, "node_errors": {} if errors == "no outputs" else errors}, 400)
            else:  # like ComfyUI: faulty branches are dropped, the rest runs, and the 200 still lists them
                self._json({"prompt_id": state.enqueue(valid), "number": 0, "node_errors": errors})
        elif path == "/queue":
            data = json.loads(body or b"{}")
            if data.get("clear"):
                state.pending.clear()
            for prompt_id in data.get("delete", []):
                if prompt_id in state.pending:
                    state.pending.remove(prompt_id)
            self._send(200)
        elif path == "/interrupt":
            state.interrupt(json.loads(body or b"{}").get("prompt_id"))
            self._send(200)
        elif path == "/upload/image":
            match = re.search(r'filename="([^"]+)"', body.decode("utf-8", errors="replace"))  # as aiohttp decodes it
            name = match.group(1) if match else "upload.bin"
            start = body.index(b"\r\n\r\n", body.index(b'filename="')) + 4
            state.files[f"input/{name}"] = body[start:body.index(b"\r\n--", start)]
            self._json({"name": name, "subfolder": "", "type": "input"})
        else:
            self._send(404)