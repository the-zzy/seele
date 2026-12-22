<#
.SYNOPSIS
Seele 快速发布工具：本地构建打包，可选上传并部署到正式环境。

.DESCRIPTION
流程：
  1. 构建前端（seele-frontend/npm run build，可用 -SkipBuild 跳过）
  2. 调用 scripts/package-release.py 打包（后端 + 前端产物 + db-ops + 部署配置）
  3. 默认仅输出发布包到 <仓库根>/release/；加 -Deploy 后自动上传到服务器并执行远端部署

远端部署脚本为 deploy/remote-deploy.sh，会完成：备份代码、解压替换（保留
.env/.venv/uploads）、数据库迁移（dry-run 后执行）、依赖安装、Nginx 合入流式接口
（保留 Certbot SSL）、重启服务并验证。

.PARAMETER Deploy
打包后自动上传并执行远端部署。

.PARAMETER SkipBuild
跳过前端构建（适用于 dist 已是最新的情况）。

.PARAMETER Version
版本号，默认读取仓库根 VERSION 文件。

.PARAMETER Remote
远端目标，格式 user@host，默认 root@8.138.165.208。

.EXAMPLE
.\deploy\release.ps1
仅构建并打包，输出到 release/。

.EXAMPLE
.\deploy\release.ps1 -Deploy
构建、打包、上传、远端部署全流程。

.EXAMPLE
.\deploy\release.ps1 -Deploy -SkipBuild
跳过前端构建直接打包部署。
#>
[CmdletBinding()]
param(
    [switch]$Deploy,
    [switch]$SkipBuild,
    [string]$Version,
    [string]$Remote = "root@8.138.165.208"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot "seele-backend\.venv\Scripts\python.exe"
$PackageScript = Join-Path $RepoRoot "scripts\package-release.py"
$RemoteDeployScript = Join-Path $RepoRoot "deploy\remote-deploy.sh"

if (-not (Test-Path -LiteralPath $VenvPython)) {
    throw "未找到项目虚拟环境 Python: $VenvPython"
}

# 1. 构建前端
if (-not $SkipBuild) {
    Write-Host "==> 构建前端..."
    Push-Location (Join-Path $RepoRoot "seele-frontend")
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
    } finally {
        Pop-Location
    }
}

# 2. 打包
Write-Host "==> 打包发布包..."
$argsList = @("$PackageScript")
if ($Version) { $argsList += "--version"; $argsList += $Version }
$pkg = & $VenvPython @argsList
if ($LASTEXITCODE -ne 0 -or -not $pkg) { throw "打包失败" }
$pkg = ($pkg | Select-Object -Last 1).Trim()
if (-not (Test-Path -LiteralPath $pkg)) { throw "发布包未生成: $pkg" }
Write-Host "发布包: $pkg"

if (-not $Deploy) {
    Write-Host "已生成发布包。加 -Deploy 可自动上传并部署。"
    return
}

# 3. 上传
$pkgName = Split-Path -Leaf $pkg
Write-Host "==> 上传发布包与部署脚本..."
$uploaded = $false
for ($i = 1; $i -le 3; $i++) {
    & scp "$pkg" "${Remote}:/tmp/$pkgName"
    if ($LASTEXITCODE -eq 0) {
        & ssh -o ConnectTimeout=15 -o BatchMode=yes $Remote "test -f /tmp/$pkgName && echo UPLOAD_OK"
        if ($LASTEXITCODE -eq 0) { $uploaded = $true; break }
    }
    Write-Host "上传校验未通过，第 $i/3 次重试..."
    Start-Sleep -Seconds 2
}
if (-not $uploaded) { throw "上传发布包失败（已重试 3 次）" }
& scp "$RemoteDeployScript" "${Remote}:/tmp/seele-deploy.sh"
if ($LASTEXITCODE -ne 0) { throw "上传部署脚本失败" }

# 4. 远端部署
Write-Host "==> 执行远端部署..."
& ssh -o ConnectTimeout=15 -o BatchMode=yes $Remote "bash /tmp/seele-deploy.sh /tmp/$pkgName"
if ($LASTEXITCODE -ne 0) { throw "远端部署失败" }

Write-Host "==> 部署完成: $pkgName"
