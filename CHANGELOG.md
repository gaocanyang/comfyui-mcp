# 更新日志

记录每个版本的改动。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

## [0.1.0] - 2026-12-13

首个公开版本。

### 新增

- 10 个 MCP 工具：`status`、`text_to_image`、`list_models`、`search_nodes`、`get_node_info`、`queue_prompt`、
  `wait_prompt`、`get_image`、`upload_image`、`cancel`。
- 两个文生图模板：`sd_checkpoint`（SD1.5 / SDXL / SD3 整合 checkpoint）和 `z_image_turbo`。
- `comfyui-mcp` 命令行入口；`mcp_server.py` 作为兼容入口保留。
- 安装脚本 `scripts/install.ps1` 和 `scripts/install.sh`。
- CI：Linux、macOS、Windows 上用 Python 3.11 到 3.13 跑 pytest，另有 ruff 检查。

### 已知限制

- `text_to_image` 只覆盖文生图模板。图生图和编辑工作流要用 `queue_prompt` 自己拼。
- `status` 列出模板时不检查模型文件是否齐全，缺文件要到调用 `text_to_image` 时才报错。
- `queue_prompt` 默认超时 300 秒，跑大模型时偏短，需要 `wait: false` 加 `wait_prompt`。
- 尚未发布到 PyPI。

[0.1.0]: https://github.com/gaocanyang/comfyui-mcp/releases/tag/v0.1.0
