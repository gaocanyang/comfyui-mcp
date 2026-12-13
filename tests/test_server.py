"""Run with: uv run pytest"""

import json
import os
import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fake_comfyui import FakeComfyUI, png  # noqa: E402

fake = FakeComfyUI()
os.environ["COMFYUI_URL"] = fake.url  # read when the server module is imported

from mcp import Client  # noqa: E402

import comfyui_mcp as mcp_server  # noqa: E402

mcp_server.POLL_INTERVAL = 0.02


@pytest.fixture
async def client():
    fake.reset()
    async with Client(mcp_server.mcp) as connected:
        yield connected


def text_of(result) -> str:
    return "\n".join(block.text for block in result.content if block.type == "text")


def sd_workflow() -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "dream.safetensors"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 64, "height": 64, "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["4", 0],
            "seed": 7, "steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "mcp/test"}},
    }


@pytest.mark.anyio
async def test_status_summarises_the_instance(client):
    result = await client.call_tool("status", {})
    assert not result.is_error
    data = result.structured_content
    assert data["version"] == "0.0.0-test"
    assert data["devices"][0]["vram_total_gb"] == 8.0
    assert data["checkpoints"] == ["dream.safetensors", "other.safetensors"]
    assert data["model_counts"]["checkpoints"] == 2
    assert data["folders"] == {"output": "X:/comfy-out"}
    assert set(data["templates"]) == {"sd_checkpoint", "z_image_turbo"}


@pytest.mark.anyio
async def test_unreachable_comfyui_returns_a_hint(client, monkeypatch):
    monkeypatch.setattr(mcp_server, "COMFYUI_URL", "http://127.0.0.1:9")  # a closed port
    result = await client.call_tool("status", {})
    assert result.is_error and "COMFYUI_URL" in text_of(result) and "Start ComfyUI" in text_of(result)


@pytest.mark.anyio
async def test_list_models_pages_searches_and_names_valid_folders(client):
    page = (await client.call_tool("list_models", {"folder": "checkpoints", "limit": 1})).structured_content
    assert page["models"] == ["dream.safetensors"] and page["total"] == 2
    assert page["has_more"] and page["next_offset"] == 1
    page = (await client.call_tool("list_models", {"search": "OTH"})).structured_content
    assert page["models"] == ["other.safetensors"] and not page["has_more"]
    result = await client.call_tool("list_models", {"folder": "nope"})
    assert result.is_error and "diffusion_models" in text_of(result)


@pytest.mark.anyio
async def test_search_nodes_ranks_and_get_node_info_normalises(client):
    nodes = (await client.call_tool("search_nodes", {"query": "ksampler"})).structured_content["nodes"]
    assert nodes[0]["type"] == "KSampler"
    info = (await client.call_tool("get_node_info", {"node_type": "KSampler"})).structured_content
    assert info["inputs"]["required"]["model"] == {"type": "MODEL"}
    assert info["inputs"]["required"]["sampler_name"]["type"] == "COMBO"
    assert info["inputs"]["required"]["cfg"]["step"] == 0.1
    assert info["outputs"] == [{"index": 0, "name": "LATENT", "type": "LATENT"}]
    video = (await client.call_tool("get_node_info", {"node_type": "SaveVideo"})).structured_content
    assert video["inputs"]["required"]["format"]["options"] == ["auto", "mp4"]
    assert "bitrate" in video["inputs"]["required"]["format"]["option_inputs"]["mp4"]["required"]
    typo = await client.call_tool("get_node_info", {"node_type": "k samplr"})
    assert typo.is_error and "KSampler" in text_of(typo)


@pytest.mark.anyio
async def test_queue_prompt_reports_validation_errors_without_queueing(client):
    result = await client.call_tool("queue_prompt", {"workflow": {"9": {"class_type": "SaveImage", "inputs": {}}}})
    assert result.is_error
    assert "node 9 (SaveImage): Required input is missing -- images" in text_of(result)
    broken = {"9": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "x"}},
              "1": {"class_type": "SaveImag", "inputs": {"images": ["9", 0]}}}
    result = await client.call_tool("queue_prompt", {"workflow": broken})
    assert result.is_error and "did you mean SaveImage?" in text_of(result)
    assert fake.prompts == []


@pytest.mark.anyio
async def test_queue_prompt_waits_and_attaches_images(client):
    fake.finish_after = 3
    result = await client.call_tool("queue_prompt", {"workflow": sd_workflow(), "wait": False})
    assert [block.type for block in result.content] == ["text"]
    payload = json.loads(text_of(result))
    assert payload["status"] == "queued"
    result = await client.call_tool("wait_prompt", {"prompt_id": payload["prompt_id"]})
    payload = json.loads(text_of(result))
    assert payload["status"] == "success"
    (output,) = payload["outputs"]
    assert output["kind"] == "image" and output["subfolder"] == "mcp"
    assert output["path"] == os.path.join("X:/comfy-out", "mcp", output["filename"])
    assert [block.type for block in result.content] == ["text", "image"]
    result = await client.call_tool("get_image", {"filename": output["filename"], "subfolder": "mcp"})
    assert json.loads(text_of(result))["width"] == 64 and result.content[1].type == "image"


@pytest.mark.anyio
async def test_queue_prompt_warns_about_skipped_nodes(client):
    workflow = sd_workflow() | {"8": {"class_type": "SaveImage", "inputs": {}}}  # a second, broken output branch
    payload = json.loads(text_of(await client.call_tool("queue_prompt", {"workflow": workflow, "return_images": False})))
    assert payload["status"] == "success"
    assert "node 8 (SaveImage): Required input is missing -- images" in payload["warnings"][0]
    assert [output["node_id"] for output in payload["outputs"]] == ["7"]


@pytest.mark.anyio
async def test_queue_prompt_reports_execution_errors(client):
    fake.fail_with = "CUDA out of memory"
    result = await client.call_tool("queue_prompt", {"workflow": sd_workflow()})
    assert result.is_error and "failed in node 1 (CheckpointLoaderSimple, RuntimeError): CUDA out of memory" in text_of(result)


@pytest.mark.anyio
async def test_timeout_then_cancel(client):
    fake.finish_after = 10**6
    result = await client.call_tool("queue_prompt", {"workflow": sd_workflow(), "timeout": 0.1, "return_images": False})
    payload = json.loads(text_of(result))
    assert payload["status"] == "running" and "wait_prompt" in payload["note"]
    result = (await client.call_tool("cancel", {"prompt_id": payload["prompt_id"]})).structured_content
    assert result == {"interrupted": [payload["prompt_id"]], "removed": []}
    result = await client.call_tool("wait_prompt", {"prompt_id": payload["prompt_id"], "return_images": False})
    assert json.loads(text_of(result))["status"] == "interrupted"
    assert (await client.call_tool("cancel", {"prompt_id": "nope"})).is_error


@pytest.mark.anyio
async def test_cancel_everything(client):
    fake.finish_after = 10**6
    for _ in range(2):
        await client.call_tool("queue_prompt", {"workflow": sd_workflow(), "wait": False})
    assert fake.running and fake.pending
    result = (await client.call_tool("cancel", {})).structured_content
    assert len(result["interrupted"]) == 1 and len(result["removed"]) == 1
    assert not fake.running and not fake.pending


@pytest.mark.anyio
async def test_text_to_image_fills_a_template(client):
    result = await client.call_tool("text_to_image", {"prompt": "a cat", "template": "z_image_turbo", "width": 768})
    payload = json.loads(text_of(result))
    assert payload["status"] == "success" and payload["template"] == "z_image_turbo"
    assert {"width": 768, "height": 1024, "steps": 8, "cfg": 1.0} == {k: payload["settings"][k] for k in ("width", "height", "steps", "cfg")}
    sent = fake.prompts[-1]
    assert sent["5"]["inputs"]["text"] == "a cat" and sent["7"]["inputs"]["width"] == 768
    assert sent["8"]["inputs"]["steps"] == 8 and sent["7"]["inputs"]["batch_size"] == 1


@pytest.mark.anyio
async def test_text_to_image_picks_a_template_or_explains_what_is_missing(client):
    fake.models["checkpoints"].clear()
    result = await client.call_tool("text_to_image", {"prompt": "a cat", "steps": 5})
    assert json.loads(text_of(result))["template"] == "z_image_turbo"  # first template whose models are all there
    fake.models["vae"].clear()
    result = await client.call_tool("text_to_image", {"prompt": "a cat"})
    assert result.is_error and "- z_image_turbo: missing vae/ae.safetensors" in text_of(result)
    assert (await client.call_tool("text_to_image", {"prompt": "a cat", "template": "nope"})).is_error


@pytest.mark.anyio
async def test_upload_image(client, tmp_path):
    source = tmp_path / "猫 cat.png"
    source.write_bytes(png())
    result = (await client.call_tool("upload_image", {"file_path": str(source)})).structured_content
    assert result["use_in_workflow"]["value"] == "猫 cat.png"
    assert (result["width"], result["height"]) == (64, 48)
    assert fake.files["input/猫 cat.png"] == source.read_bytes()
    assert (await client.call_tool("upload_image", {"file_path": str(tmp_path / "missing.png")})).is_error
    (tmp_path / "notes.txt").write_text("not an image")
    assert (await client.call_tool("upload_image", {"file_path": str(tmp_path / "notes.txt")})).is_error


def test_version_is_only_written_in_pyproject():
    with open(mcp_server.PROJECT_FILE, "rb") as file:
        expected = tomllib.load(file)["project"]["version"]
    assert mcp_server._version() == expected
