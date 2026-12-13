# comfyui-mcp

给 OpenCode 等 MCP 客户端用的轻量 ComfyUI MCP 服务器。核心代码只有一个文件（`comfyui_mcp/__init__.py`），10 个工具，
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

在 OpenCode 里工具名带服务器前缀，例如 `comfyui-mcp_status`；Code Mode 下写作 `tools["comfyui-mcp"].status()`。
工具失败时返回一段文字，写明原因和下一步，例如 ComfyUI 没启动、节点名拼错、模型文件缺失。

## 安装

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。完整步骤（含一键脚本和模型下载建议）见 [INSTALL.md](INSTALL.md)。

```sh
git clone https://github.com/gaocanyang/comfyui-mcp.git
cd comfyui-mcp
uv sync          # 或者直接运行 scripts/install.ps1 (Windows) / scripts/install.sh (macOS/Linux)
```

`uv sync` 会创建 `.venv`，安装 `mcp` 2.x、`httpx2` 和 `pillow`，并把本包以可编辑方式装进去，之后可以用 `uv run comfyui-mcp` 启动。

## 接入 OpenCode

用 OpenCode 自带的命令注册，把路径换成你克隆仓库的位置：

```sh
opencode mcp add comfyui-mcp --global --env COMFYUI_URL=http://127.0.0.1:8188 -- <仓库路径>\.venv\Scripts\python.exe <仓库路径>\mcp_server.py
```

macOS 和 Linux 上的解释器路径是 `<仓库路径>/.venv/bin/python`。

这条命令会在 `~/.config/opencode/opencode.json` 里写入下面这段，手动编辑也可以：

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

改完配置后 OpenCode 会自动重载，`opencode mcp list` 可以查看连接状态。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `COMFYUI_URL` | `http://127.0.0.1:8188` | ComfyUI 地址 |
| `COMFYUI_HTTP_TIMEOUT` | `30` | 单次 HTTP 请求超时（秒） |

## 出图模板

`text_to_image` 往 `comfyui_mcp/templates/` 里的工作流模板填值。模板是 ComfyUI 的 API 格式工作流，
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
要支持新模型，在 ComfyUI 里把调好的工作流导出为 API 格式，把提示词等改成占位符，存成 `comfyui_mcp/templates/<名字>.json`。

## 图生图实测：按参考图替换角色

2026-12-11 在 ComfyUI 0.46.2、RTX 4060 Laptop（8 GB 显存）、16 GB 内存的机器上，用 Qwen-Image-Edit-2511（GGUF Q4_K_M）
完成了一次完整任务：把一张电影海报里的两个角色，分别换成另外两张图里的角色。
全程只用了 `upload_image`、`list_models`、`get_node_info` 和 `queue_prompt`，没有用蒙版。

**环境**（下载地址见 [INSTALL.md](INSTALL.md) 第 5 节）：

| 文件 | 放到 |
| --- | --- |
| `qwen-image-edit-2511-Q4_K_M.gguf` | `diffusion_models/` |
| `qwen_2.5_vl_7b_fp8_scaled.safetensors` | `text_encoders/` |
| `qwen_image_vae.safetensors` | `vae/` |
| `Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors` | `loras/` |

另需自定义节点 [ComfyUI-GGUF](https://github.com/city96/ComfyUI-GGUF) 和它依赖的 `gguf` 包，否则 `.gguf` 主模型加载不了。

**工作流**（API 格式）：

- 模型：`UnetLoaderGGUF` → `LoraLoaderModelOnly`（Lightning，强度 1.0）→ `ModelSamplingAuraFlow`（shift 3.0）→ `KSampler`
  （4 步，cfg 1.0，euler / simple）。Lightning LoRA 把默认的 50 步压到 4 步。
- 条件：`CLIPLoader`（type 为 `qwen_image`）+ `VAELoader` + 三个 `LoadImage` → `TextEncodeQwenImageEditPlus`，作为正向条件；
  负向条件用 `ConditioningZeroOut` 占位，cfg 为 1 时不参与计算。
- 画布：`EmptySD3LatentImage` 960×1280 → `KSampler` → `VAEDecode` → `SaveImage`。

**用法要点**：

- `image1` 是被编辑的底图，`image2`、`image3` 是参考图，提示词里用「图2」「图3」指代。
- 底图只有 480×640，先放大到约 100 万像素再编辑，模型在这个分辨率下最稳。
- 每次要跑 2 到 5 分钟，`queue_prompt` 默认的 300 秒超时偏短，要用 `wait: false` 提交后再用 `wait_prompt` 调大超时等待。

**结果**（共 10 次生成）：

| 做法 | 结果 |
| --- | --- |
| 单步：底图 + 两张参考图，一句指令替换两人 | 女孩稳定还原，发色、眼睛、服装、画风都对；男士继承原角色的举杖动作和前后遮挡。但 4 次里男士都保留了原角色的圆顶礼帽，写「不戴帽子」无效 |
| 单步，加强措辞并提到 8 步 | 帽子去掉了，但女孩被缩小成小孩体型，比例错误 |
| 两步：先去掉底图里的帽子，再做替换 | 去帽那一步很干净，但第二步替换不完整，男士几乎没变，原角色的外套露在女孩身后 |
| 两步：先正常替换，再对成品单独去帽 | **最终采用**。两次去帽都干净，其余画面不变 |

成品两张，区别只在男士：一张保持参考图的漫画线稿画风，一张被画成偏写实的海报质感。

**踩到的坑**：

- 单步结果看种子。除帽子外，还出现过原角色的衣服露出一截、左侧角色几乎没被替换，要多跑几个种子再挑。
- 参考图的顺序和提示词里的描述顺序会改变主次。男士排到前面时，女孩被画小了。
- 参考图的姿势优先于底图的姿势。女孩始终是参考图里的站姿，没有变成原角色双手插兜的样子；男士的动作则跟底图走。
- 服装会残留一点原角色的东西，例如领带、怀表链、花纹马甲。
- 男士的画风不稳定，同一组输入有时是漫画线稿，有时偏写实。
- 标题和文字是模型重新画的，不是原图像素，但肉眼基本一致。

**耗时**（960×1280、模型已加载）：单图编辑 91–136 秒，三图替换 202–326 秒，有一次 966 秒，是 16 GB 内存换页造成的。
最终方案两步合计约 5.5 分钟。

### 评价

- 能力：一句话完成多图参考的角色替换，不用蒙版，现有 10 个工具够用，MCP 本身不用改。
- 质量：角色还原和动作继承都到了可用水平。剩余问题是女孩的姿势不跟底图、少量服装残留、男士画风看种子。
- 速度：单张 2 到 5 分钟，比文生图模板慢得多；16 GB 内存是主要瓶颈。
- 缺口：`text_to_image` 只覆盖文生图模板，编辑工作流要靠 agent 用 `queue_prompt` 手工拼，每次都要重新查节点。
- 另注：`status` 列出模板时不检查模型文件是否齐全，缺文件要到调用 `text_to_image` 时才报错。

## 测试

```sh
uv run pytest
```

测试用 `tests/fake_comfyui.py` 模拟 ComfyUI 的接口，不需要显卡和模型。

## 许可证

[MIT](LICENSE)