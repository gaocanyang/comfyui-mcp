# comfyui-mcp 一键安装（Windows PowerShell 5.1+）
# 做四件事：安装 uv -> uv sync 装依赖 -> 注册到 OpenCode -> 检查 ComfyUI 可达
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -ComfyUrl http://127.0.0.1:8188
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -NoRegister   # 只装依赖，不改 OpenCode 配置

#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$ComfyUrl = "http://127.0.0.1:8188",
    [switch]$NoRegister
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$server = Join-Path $repo "mcp_server.py"
$python = Join-Path $repo ".venv\Scripts\python.exe"

Write-Host "==> comfyui-mcp 安装"
Write-Host "    仓库: $repo"

# ---- 1. uv（包管理器；Python 由 uv 按 .python-version 自动准备） ----
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    Write-Host "==> 已安装 uv: $(uv --version)"
} else {
    Write-Host "==> 未找到 uv，开始安装..."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    $installed = $false
    if ($winget) {
        try {
            winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements
            $installed = $true
        } catch {
            Write-Warning "winget 安装失败：$($_.Exception.Message)"
        }
    }
    if (-not $installed) {
        Write-Host "==> 回退到 uv 官方安装脚本"
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
    }
    # 让当前会话立刻能看到新装的 uv
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uv) {
        throw "uv 已安装但当前会话找不到，请关闭并重新打开终端后再次运行本脚本"
    }
    Write-Host "==> uv 安装完成: $(uv --version)"
}

# ---- 2. 依赖 ----
Write-Host "==> uv sync（创建 .venv 并安装依赖）"
Push-Location $repo
try { uv sync } finally { Pop-Location }
if (-not (Test-Path $python)) {
    throw "uv sync 未生成 $python，请检查上方输出"
}
Write-Host "==> 解释器: $python"

# ---- 3. 注册到 OpenCode ----
if ($NoRegister) {
    Write-Host "==> 按要求跳过注册。手动注册命令："
    $cmd = 'opencode mcp add comfyui-mcp --global --env COMFYUI_URL=' + $ComfyUrl + ' -- ' + $python + ' ' + $server
    Write-Host ("    " + $cmd)
} else {
    $oc = Get-Command opencode -ErrorAction SilentlyContinue
    if ($oc) {
        Write-Host "==> 注册到 OpenCode（global）"
        & opencode mcp add comfyui-mcp --global --env "COMFYUI_URL=$ComfyUrl" -- $python $server
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "opencode mcp add 返回 $LASTEXITCODE，可改用手动方式（见 INSTALL.md）"
        }
    } else {
        Write-Warning "未找到 opencode 命令，跳过自动注册。装好 OpenCode 后运行："
    $cmd = 'opencode mcp add comfyui-mcp --global --env COMFYUI_URL=' + $ComfyUrl + ' -- ' + $python + ' ' + $server
    Write-Host ("    " + $cmd)
    }
}

# ---- 4. 检查 ComfyUI ----
Write-Host "==> 检查 ComfyUI（$ComfyUrl）"
try {
    $stats = Invoke-RestMethod -Uri "$ComfyUrl/system_stats" -TimeoutSec 3
    Write-Host "    ComfyUI 在线，版本 $($stats.system.comfyui_version)"
} catch {
    Write-Warning "无法访问 $ComfyUrl —— 使用前请先启动 ComfyUI（本工具不负责启动它）"
}

Write-Host ""
Write-Host "完成。在 OpenCode 里运行 /mcp 或 'opencode mcp list' 确认 comfyui-mcp 已连接，"
Write-Host "然后让 agent 调用 comfyui-mcp_status 试一次。"
