# 安装指南

从零开始把 comfyui-mcp 跑起来：装前置环境 → 装本工具 → 启动 ComfyUI → 验证。
不想看说明的话，Windows 直接运行 `scripts\install.ps1`，macOS/Linux 运行 `scripts/install.sh`，
脚本负责装 uv、装依赖、注册到 OpenCode 并检查 ComfyUI 是否在线（对应第 0、2、3、4 步），不会克隆仓库，也不下载模型。

## 0. 前置环境

| 依赖 | 版本 | 说明 |
| --- | --- | --- |
| ComfyUI | ≥ 0.46 | 本工具只是客户端，**不包含也不负责启动** ComfyUI。推荐 [Comfy Desktop](https://www.comfy.org/download) 或手动部署 |
| OpenCode | 最新版 | MCP 客户端，[opencode.ai](https://opencode.ai) |
| uv | 最新版 | Python 包管理器，脚本会自动安装；没有它也可以用系统 Python 3.11+ 手动建 venv |
| GPU | 8 GB+ 显存 | 跑 Z-Image Turbo 够用；更大的编辑模型见下文「模型建议」 |
| 网络 | 能访问 ComfyUI 的 HTTP 接口 | 默认 `http://127.0.0.1:8188` |

确认 ComfyUI 可达：

```sh
curl http://127.0.0.1:8188/system_stats
```

## 1. 获取仓库

```sh
git clone https://github.com/gaocanyang/comfyui-mcp.git
cd comfyui-mcp
```

## 2. 安装依赖

推荐用 uv（会按 `.python-version` 自动准备 Python）：

```sh
uv sync
```

没有 uv 时手动建 venv（Python 3.11+）：

```sh
python -m venv .venv
# Windows:
.venv\Scripts\python.exe -m pip install -e .
# macOS/Linux:
.venv/bin/python -m pip install -e .
```

依赖只有 `mcp` 2.x、`httpx2` 和 `pillow`。两种方式都会把本包本身也装上，所以 `.venv` 里会多出一个
`comfyui-mcp` 命令，效果和 `python mcp_server.py` 相同；`pip install -e .` 需要联网下载构建工具 hatchling。

## 3. 注册到 OpenCode

自动（推荐）：

```sh
# Windows:
opencode mcp add comfyui-mcp --global --env COMFYUI_URL=http://127.0.0.1:8188 -- "%CD%\.venv\Scripts\python.exe" "%CD%\mcp_server.py"
# macOS/Linux:
opencode mcp add comfyui-mcp --global --env COMFYUI_URL=http://127.0.0.1:8188 -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"
```

或手动编辑 `~/.config/opencode/opencode.json`：

```jsonc
{
  "mcp": {
    "servers": {
      "comfyui-mcp": {
        "type": "local",
        "command": [
          "<仓库路径>/.venv/Scripts/python.exe",
          "<仓库路径>/mcp_server.py"
        ],
        "environment": { "COMFYUI_URL": "http://127.0.0.1:8188" }
      }
    }
  }
}
```

命令末尾的 `python.exe mcp_server.py` 也可以直接换成 `.venv\Scripts\comfyui-mcp.exe`
（macOS/Linux 是 `.venv/bin/comfyui-mcp`），两者等价。
Windows 下 command 第一项写 `.venv/Scripts/python.exe`，macOS/Linux 写 `.venv/bin/python`。
改完配置 OpenCode 会自动重载，`opencode mcp list` 查看连接状态。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `COMFYUI_URL` | `http://127.0.0.1:8188` | ComfyUI 地址 |
| `COMFYUI_HTTP_TIMEOUT` | `30` | 单次 HTTP 请求超时（秒） |

## 4. 验证

在 OpenCode 里让 agent 调一次 `comfyui-mcp_status`（Code Mode 下是 `tools["comfyui-mcp"].status()`），
返回版本、显卡和模型列表即成功。再试 `comfyui-mcp_text_to_image` 生成一张小图。

## 5. 模型建议（可选）

本工具自带两个文生图模板，模型文件要自己放进 ComfyUI 的模型目录
（Comfy Desktop 默认是 `<数据目录>\ComfyUI-Shared\models\`）：

**Z-Image Turbo**（8 步出图，8 GB 显存可跑，中英文文字渲染好）：

| 文件 | 大小 | 放到 |
| --- | --- | --- |
| `z_image_turbo_bf16.safetensors` | 11.5 GB | `diffusion_models/` |
| `qwen_3_4b.safetensors` | 7.5 GB | `text_encoders/` |
| `ae.safetensors` | 0.31 GB | `vae/` |

来源：HuggingFace `Comfy-Org/Z-Image-Turbo`（`split_files/` 下）。

**图生图/编辑模型**：Z-Image Turbo 只能文生图。要「按指令改图、多图融合」，装
Qwen-Image-Edit-2511（GGUF 量化版，需要先装 [ComfyUI-GGUF](https://github.com/city96/ComfyUI-GGUF)
自定义节点）：

| 文件 | 大小 | 放到 |
| --- | --- | --- |
| `qwen-image-edit-2511-Q4_K_M.gguf` | 12.0 GB | `diffusion_models/`（或 UNET） |
| `qwen_2.5_vl_7b_fp8_scaled.safetensors` | 8.7 GB | `text_encoders/` |
| `qwen_image_vae.safetensors` | 0.24 GB | `vae/` |
| Lightning 4 步 LoRA（可选加速） | 0.79 GB | `loras/` |

来源：`unsloth/Qwen-Image-Edit-2511-GGUF`、`Comfy-Org/Qwen-Image`、`lightx2v/Qwen-Image-Edit-2511-Lightning`。
注意：三件套合计超过 8 GB 显存，ComfyUI 会自动把部分权重放到内存，**能跑但每张图明显变慢**；
显存更小或内存紧张时选 Q3_K_M（9.2 GB）并配 Lightning LoRA。

装好后编辑模型没有现成模板，按 README 的说明在 ComfyUI 里把调好的工作流导出为 API 格式，
存到本仓库的 `comfyui_mcp/templates/` 目录即可用 `text_to_image` 一键调用。

## 常见问题

- **OpenCode 里看不到工具**：先 `opencode mcp list` 看 comfyui 是否 failed；多半是 python 路径写错
  （Windows 是 `.venv\Scripts\python.exe`，macOS/Linux 是 `.venv/bin/python`）。
- **工具报 "Cannot reach ComfyUI"**：ComfyUI 没启动，或 `COMFYUI_URL` 指向了错误端口。
- **text_to_image 报缺模型文件**：错误信息会列出缺哪些，对照第 5 节补齐。
- **出图很慢或爆内存**：显存不足时 ComfyUI 会换页到内存；换量化小的模型文件，并关掉其他占显存的程序。
