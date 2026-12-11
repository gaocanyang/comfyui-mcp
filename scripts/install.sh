#!/usr/bin/env bash
# comfyui-mcp 一键安装（macOS / Linux）
# 做四件事：安装 uv -> uv sync 装依赖 -> 注册到 OpenCode -> 检查 ComfyUI 可达
#
# 用法：
#   ./scripts/install.sh
#   ./scripts/install.sh --comfy-url http://127.0.0.1:8188
#   ./scripts/install.sh --no-register        # 只装依赖，不改 OpenCode 配置

set -euo pipefail

COMFY_URL="http://127.0.0.1:8188"
NO_REGISTER=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --comfy-url) COMFY_URL="$2"; shift 2 ;;
        --no-register) NO_REGISTER=1; shift ;;
        *) echo "未知参数: $1" >&2; exit 1 ;;
    esac
done

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="$REPO/mcp_server.py"
PYTHON="$REPO/.venv/bin/python"

echo "==> comfyui-mcp 安装"
echo "    仓库: $REPO"

# ---- 1. uv（包管理器；Python 由 uv 按 .python-version 自动准备） ----
if command -v uv >/dev/null 2>&1; then
    echo "==> 已安装 uv: $(uv --version)"
else
    echo "==> 未找到 uv，开始安装（官方脚本）"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
    command -v uv >/dev/null 2>&1 || { echo "uv 安装后仍不可用，请重新打开终端再运行本脚本" >&2; exit 1; }
    echo "==> uv 安装完成: $(uv --version)"
fi

# ---- 2. 依赖 ----
echo "==> uv sync（创建 .venv 并安装依赖）"
(cd "$REPO" && uv sync)
[[ -x "$PYTHON" ]] || { echo "uv sync 未生成 $PYTHON，请检查上方输出" >&2; exit 1; }
echo "==> 解释器: $PYTHON"

# ---- 3. 注册到 OpenCode ----
if [[ "$NO_REGISTER" == "1" ]]; then
    echo "==> 按要求跳过注册。手动注册命令："
    echo "    opencode mcp add comfyui-mcp --global --env COMFYUI_URL=$COMFY_URL -- $PYTHON $SERVER"
elif command -v opencode >/dev/null 2>&1; then
    echo "==> 注册到 OpenCode（global）"
    opencode mcp add comfyui-mcp --global --env "COMFYUI_URL=$COMFY_URL" -- "$PYTHON" "$SERVER" || \
        echo "opencode mcp add 失败，可改用手动方式（见 INSTALL.md）" >&2
else
    echo "==> 未找到 opencode 命令，跳过自动注册。装好 OpenCode 后运行：" >&2
    echo "    opencode mcp add comfyui-mcp --global --env COMFYUI_URL=$COMFY_URL -- $PYTHON $SERVER"
fi

# ---- 4. 检查 ComfyUI ----
echo "==> 检查 ComfyUI（$COMFY_URL）"
if curl -fsS --max-time 3 "$COMFY_URL/system_stats" >/dev/null 2>&1; then
    echo "    ComfyUI 在线"
else
    echo "    警告：无法访问 $COMFY_URL —— 使用前请先启动 ComfyUI" >&2
fi

echo
echo "完成。在 OpenCode 里运行 /mcp 或 'opencode mcp list' 确认 comfyui-mcp 已连接，"
echo "然后让 agent 调用 comfyui-mcp_status 试一次。"
