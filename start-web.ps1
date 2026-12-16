#Requires -Version 5.1
<#
.SYNOPSIS
    AfsimLangGraph 单机 B/S 工作台一键启动脚本（Windows PowerShell 5.1 兼容）。

.DESCRIPTION
    - 自动定位项目虚拟环境 `.venv\Scripts\python.exe` 并启动 FastAPI 工作台；
    - 启动前检测前端构建产物 `web\dist\index.html`，缺失时提示或按 `-Build` 自动构建；
    - 只做本地单机启动，不修改任何全局环境变量，不输出任何敏感凭据。

.PARAMETER Port
    监听端口，默认 8000。

.PARAMETER Host
    监听地址（参数别名 Host，脚本内变量名为 ListenHost，避免与 PowerShell 只读变量冲突），默认 127.0.0.1。

.PARAMETER Build
    前端构建产物缺失时，自动在 `web\` 目录执行 `npm.cmd run build`。

.PARAMETER CheckOnly
    仅执行启动前自检（环境诊断 + 端口占用探测），输出中文结果后退出。

.PARAMETER NoBrowser
    启动后不自动打开浏览器（默认会打开）。

.PARAMETER SkipCheck
    启动时跳过轻量自检摘要打印。

.EXAMPLE
    .\start-web.ps1
    .\start-web.ps1 -Port 8001 -NoBrowser
    .\start-web.ps1 -CheckOnly
    .\start-web.ps1 -Build
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [Alias("Host")]
    [string]$ListenHost = "127.0.0.1",
    [switch]$Build,
    [switch]$CheckOnly,
    [switch]$NoBrowser,
    [switch]$SkipCheck
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
if (-not $ScriptDir) {
    $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
}

function Write-Info {
    param([string]$Message)
    Write-Host $Message
}

function Write-WarnLine {
    param([string]$Message)
    Write-Host $Message -ForegroundColor Yellow
}

function Write-ErrorLine {
    param([string]$Message)
    Write-Host $Message -ForegroundColor Red
}

if ($Port -lt 1 -or $Port -gt 65535) {
    Write-ErrorLine "[错误] -Port 必须在 1-65535 之间（当前值：$Port）。"
    exit 2
}

if ([string]::IsNullOrWhiteSpace($ListenHost)) {
    Write-ErrorLine "[错误] -Host 不能为空，默认值为 127.0.0.1。"
    exit 2
}

$Python = Join-Path $ScriptDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    Write-ErrorLine "[错误] 未找到项目虚拟环境解释器：$Python"
    Write-Info "排查建议："
    Write-Info "  1. 确认在项目根目录执行本脚本，且 `.venv` 目录存在；"
    Write-Info "  2. 如虚拟环境缺失，在项目根执行：py -3.12 -m venv .venv"
    Write-Info "  3. 创建后安装依赖：.venv\Scripts\python.exe -m pip install -e `".[web]`""
    Write-Info "  4. 如使用 uv：uv venv .venv 后再 uv pip install --python .venv\Scripts\python.exe -e `".[web]`""
    exit 1
}

$WebDir = Join-Path $ScriptDir "web"
$IndexHtml = Join-Path $WebDir "dist\index.html"
# -CheckOnly 严格只读：不检测/提示前端产物，也不触发 -Build 构建
if (-not $CheckOnly) {
    if (-not (Test-Path -LiteralPath $IndexHtml)) {
        if ($Build) {
            $Npm = Get-Command "npm.cmd" -ErrorAction SilentlyContinue
            if (-not $Npm) {
                Write-ErrorLine "[错误] 未找到 npm.cmd，无法自动构建前端。"
                Write-Info "请安装 Node.js 18+ 并确认 npm.cmd 在 PATH 中，或在 web 目录手动执行 npm.cmd install 与 npm.cmd run build。"
                exit 1
            }
            Write-Info "[构建] 未找到 web\dist\index.html，正在 web 目录执行 npm.cmd run build ..."
            if (-not (Test-Path -LiteralPath (Join-Path $WebDir "node_modules"))) {
                Write-WarnLine "[提醒] 未找到 web\node_modules；若构建失败，请先执行：cd web; npm.cmd install"
            }
            Push-Location -LiteralPath $WebDir
            $PrevBuildErrorAction = $ErrorActionPreference
            # 原生命令把正常告警写到 stderr 时，PowerShell 5.1 在 Stop 模式下会抛
            # NativeCommandError；构建期间临时改用 Continue，统一以 $LASTEXITCODE 判定。
            $ErrorActionPreference = "Continue"
            try {
                & "npm.cmd" run build
                $BuildExit = $LASTEXITCODE
            }
            finally {
                $ErrorActionPreference = $PrevBuildErrorAction
                Pop-Location
            }
            if ($null -eq $BuildExit) { $BuildExit = 0 }
            if ($BuildExit -ne 0) {
                Write-ErrorLine "[错误] 前端构建失败（退出码 $BuildExit）。可在 web 目录手动执行 npm.cmd install 后重试 npm.cmd run build。"
                exit 1
            }
            Write-Info "[构建] 前端构建完成：$IndexHtml"
        }
        else {
            Write-WarnLine "[提醒] 未找到前端构建产物：$IndexHtml"
            Write-Info "  后端仍会启动，但单进程托管页面会显示缺失；可加 -Build 自动构建，"
            Write-Info "  或在 web 目录执行：npm.cmd install; npm.cmd run build"
        }
    }
}

$ServerArgs = @(
    "-m", "afsim_lg.web.server",
    "--host", $ListenHost,
    "--port", $Port.ToString()
)

if ($CheckOnly) {
    $ServerArgs += "--check"
}
else {
    if (-not $NoBrowser) {
        $ServerArgs += "--open"
    }
    if ($SkipCheck) {
        $ServerArgs += "--skip-check"
    }
}

if (-not $CheckOnly) {
    Write-Info "[启动] 使用解释器：$Python"
    Write-Info "[启动] 监听地址：$ListenHost`:$Port"
}

$PrevRunErrorAction = $ErrorActionPreference
# uvicorn 的常规日志/告警可能写入 stderr，Stop 模式下 PS 5.1 会误抛 NativeCommandError；
# 运行期间临时改用 Continue，统一按 $LASTEXITCODE 透传退出码并在 finally 还原。
$ErrorActionPreference = "Continue"
try {
    & $Python @ServerArgs
    $ExitCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $PrevRunErrorAction
}
if ($null -eq $ExitCode) {
    $ExitCode = 0
}
exit $ExitCode