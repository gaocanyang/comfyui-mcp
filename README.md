# comfyui-mcp

给 OpenCode 等 MCP 客户端用的轻量 ComfyUI MCP 服务器。一个文件 `mcp_server.py`，10 个工具，
通过 ComfyUI 自带的 HTTP 接口工作，不需要在 ComfyUI 里安装插件。

需求与验收标准见 [requirement.md](requirement.md)。

## 工具

| 工具 | 作用 |
| --- | --- |
| `status` | 检查连接；返回版本、显卡与显存、队列、模型数量、目录和可用的出图模板 |
| `text_to_image` | 一次调用出图：按模板填入提示词、尺寸、步数等，排队、等待并直接返回图片 |
| `list_models` | 列出某个模型文件夹里的文件，即加载器节点要填的名字；支持搜索和分页 |
| `search_nodes` | 按关键词查找节点类型 |
| `get_node_info` | 查看一个节点的输入（类型、默认值、取值范围）和输出 |
| `queue_prompt` | 提交 API 格式的工作流，默认等到完成并附上生成的图片 |
| `wait_prompt` | 继续等待一个已提交的任务 |
| `get_image` | 读取 ComfyUI 里的图片，可以是输出图或上传的输入图 |
| `upload_image` | 把本地图片上传到 ComfyUI 的 input 目录，供 `LoadImage` 节点使用 |
| `cancel` | 中断正在运行的任务，或清空等待中的队列 |

在 OpenCode 里工具名带服务器前缀，例如 `comfyui_status`；Code Mode 下写作 `tools.comfyui.status()`。
工具失败时返回一段文字，写明原因和下一步，例如 ComfyUI 没启动、节点名拼错、模型文件缺失。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。完整步骤（含一键脚本和模型下载建议）见 [INSTALL.md](INSTALL.md)。

```sh
git clone https://github.com/<用户名>/comfyui-mcp.git
cd comfyui-mcp
uv sync          # 或者直接运行 scripts/install.ps1 (Windows) / scripts/install.sh (macOS/Linux)
```

`uv sync` 会创建 `.venv`，并安装 `mcp` 2.x、`httpx2` 和 `pillow`。

## 接入 OpenCode

用 OpenCode 自带的命令注册，把路径换成你克隆仓库的位置：

```sh
opencode mcp add comfyui --global --env COMFYUI_URL=http://127.0.0.1:8188 -- <仓库路径>\.venv\Scripts\python.exe <仓库路径>\mcp_server.py
```

macOS 和 Linux 上的解释器路径是 `<仓库路径>/.venv/bin/python`。

这条命令会在 `~/.config/opencode/opencode.json` 里写入下面这段，手动编辑也可以：

```jsonc
{
  "mcp": {
    "servers": {
      "comfyui": {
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

改完配置后 OpenCode 会自动重载，`opencode mcp list` 可以查看连接状态。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `COMFYUI_URL` | `http://127.0.0.1:8188` | ComfyUI 地址 |
| `COMFYUI_HTTP_TIMEOUT` | `30` | 单次 HTTP 请求超时（秒） |

## 出图模板

`text_to_image` 往 `templates/` 里的工作流模板填值。模板是 ComfyUI 的 API 格式工作流，
也就是 Workflow → Export (API) 导出的格式，字符串里可以放占位符：

| 占位符 | 含义 |
| --- | --- |
| `{{prompt}}`、`{{negative_prompt}}` | 正向、负向提示词 |
| `{{width\|1024}}`、`{{height\|1024}}` | 宽高；竖线后面是调用方没传时的默认值 |
| `{{steps\|20}}`、`{{cfg\|7.0}}`、`{{batch_size\|1}}` | 步数、引导强度、张数 |
| `{{seed}}` | 种子，没传时随机 |
| `{{filename_prefix\|ComfyUI/mcp/xxx}}` | 输出文件名前缀，`/` 后面是子目录 |
| `{{checkpoint}}` | 模型文件，没传时取该文件夹里的第一个 |

模板顶层可以写一行 `"_description": "..."`，`status` 会显示它。自带两个模板：

- `sd_checkpoint`：SD1.5、SDXL、SD3 这类整合 checkpoint。
- `z_image_turbo`：Z-Image Turbo，需要 `diffusion_models/z_image_turbo_bf16.safetensors`、
  `text_encoders/qwen_3_4b.safetensors` 和 `vae/ae.safetensors`；参数与 ComfyUI 0.46 的默认工作流一致。

`text_to_image` 不指定模板时，会选第一个模型文件齐全的模板；缺文件时列出缺的是哪个。
要支持新模型，在 ComfyUI 里把调好的工作流导出为 API 格式，把提示词等改成占位符，存成 `templates/<名字>.json`。

## 图生图实测

2026-12-08 在 ComfyUI 0.46.2 + Z-Image Turbo（bf16）、RTX 4060 Laptop 8 GB 显存、16 GB 内存的机器上，
用`upload_image` 和 `queue_prompt` 手工拼工作流，测试了“把海报里的两个角色换成另外两张图里的角色”。
Z-Image Turbo 只能文生图，看不到参考图，结果如下：

| 做法 | 结果 |
| --- | --- |
| 局部重绘去掉原角色、补出背景 | 可用。蒙版盖到标题文字时字会被改坏，需要在生成后把原文字贴回去 |
| 抠出角色合成到补好的背景上，再做低强度图生图融合（denoise 0.30） | 效果最好，角色原貌基本保留。denoise 提到 0.50 后面部改动明显 |
| 只用文字描述角色、整片区域重新生成 | 服装能对上，长相和原角色无关；蒙版上沿切平时头会被削掉，蒙版盖到标题时模型会把字母补全而不画头 |
| 单独重绘一个椭圆形的头部区域 | 不可用，得到边缘生硬的悬浮头部 |

结论：工具链够用，角色替换这类任务能做完，成品可用；但当前模型只能「抠图合成 + 低强度融合」，
做不到参考图驱动的真正编辑，瓶颈在模型而不是 MCP。

- 模型加载后，960×1280、8 步的一张图约 35 秒；第一次运行要加载模型，明显更慢（未计时）。
- 想让角色摆出海报里的姿势并完全保留原貌，需要换支持参考图的编辑模型，当前模型做不到。
- 蒙版用 `LoadImageMask` 的 red 通道传入；扩展名是 `.jpg` 但实际为 WebP 的文件可以正常加载。
- `status` 列出模板时不检查模型文件是否齐全，缺文件要到调用 `text_to_image` 时才报错。

### 评价

- 质量：合成 + 融合（denoise 0.30）是最佳路线，角色原貌和海报氛围都保住了；纯重绘版的服装对得上，长相不相关。
- 速度：模型常驻后 960×1280、8 步约 35 秒一张，够用；主要时间花在首次加载和反复试错上。
- 缺口：MCP 没有画蒙版、抠图的工具，蒙版要靠外部脚本准备，是这次流程里最容易出错的一步。
- 下一步：要按指令改图或换姿势，得装 Qwen-Image-Edit 这类编辑模型（8 GB 显存跑量化版），MCP 本身不用改。

## 测试

```sh
uv run pytest
```

测试用 `tests/fake_comfyui.py` 模拟 ComfyUI 的接口，不需要显卡和模型。

## 许可证

[MIT](LICENSE)