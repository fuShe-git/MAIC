<#
.SYNOPSIS
    MAIC 一键打包发布脚本：构建前端 -> 组装发布目录 -> 输出 zip 到 projectList/。

.DESCRIPTION
    发布包结构（zip 根目录下直接展开）：
        dist/      前端静态产物
        server/    后端源码、requirements.txt、.env.example、start_prod.*
        deploy/    nginx.conf.example

    打包时排除：node_modules/、server/outputs/、server/resource/、server/.env、
    server/.venv/、__pycache__/、*.pyc 等。

.PARAMETER Version
    可选的发布版本号。不传时输出 maic-release.zip（不带版本号）；
    传入时输出 maic-release-<Version>.zip。

.PARAMETER SkipBuild
    跳过 npm ci / npm run lint:package / npm run build，直接使用现有 dist/ 目录。

.PARAMETER SkipLint
    跳过 npm run lint:package（仍会构建）。

.NOTES
    打包时的代码检查走 lint:package（配置 eslint.config.package.js）：
    仅忽略「声明了但未使用」类规则（@typescript-eslint/no-unused-vars），
    其他 ESLint 报错依旧中断打包；日常 npm run lint 不受影响。

.EXAMPLE
    npm run package                                # projectList/maic-release.zip
    npm run package -- -Version 0.2                # projectList/maic-release-0.2.zip
    npm run package -- -SkipBuild                  # 复用现有 dist/ 重新组装
#>
[CmdletBinding()]
param(
    [string]$Version = "",
    [switch]$SkipBuild,
    [switch]$SkipLint
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

$DistDir = Join-Path $Root "dist"
$ServerDir = Join-Path $Root "server"
$DeployDir = Join-Path $Root "deploy"
$OutputDir = Join-Path $Root "projectList"
$Version = "$Version".Trim()
if ([string]::IsNullOrWhiteSpace($Version)) {
    $ZipName = "maic-release.zip"
}
else {
    $ZipName = "maic-release-$Version.zip"
}
$ZipPath = Join-Path $OutputDir $ZipName

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Invoke-Npm([string[]]$Arguments) {
    # 优先用 npm.cmd，避免 PowerShell 执行策略拦截 npm.ps1
    $npmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($npmCmd) { & $npmCmd.Source @Arguments } else { & npm @Arguments }
    if ($LASTEXITCODE -ne 0) {
        throw ("npm {0} failed with exit code {1}" -f ($Arguments -join " "), $LASTEXITCODE)
    }
}

function Copy-Tree {
    param(
        [Parameter(Mandatory)][string]$Source,
        [Parameter(Mandatory)][string]$Destination,
        [string[]]$ExcludeDirs = @(),
        [string[]]$ExcludeFiles = @()
    )
    if (-not (Test-Path -LiteralPath $Source)) { throw "Source directory not found: $Source" }
    $rbArgs = @($Source, $Destination, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
    if ($ExcludeDirs.Count -gt 0) { $rbArgs += "/XD"; $rbArgs += $ExcludeDirs }
    if ($ExcludeFiles.Count -gt 0) { $rbArgs += "/XF"; $rbArgs += $ExcludeFiles }
    & robocopy @rbArgs | Out-Null
    # robocopy 约定：0-7 为成功（含“有文件被复制”），>=8 才是失败
    if ($LASTEXITCODE -ge 8) { throw ("robocopy failed ({0}): {1}" -f $LASTEXITCODE, $Source) }
    $global:LASTEXITCODE = 0
}

# ---------- 1. 构建前端 ----------
if ($SkipBuild) {
    Write-Step "Skip build, reuse existing dist/"
}
else {
    Write-Step "Install dependencies and build frontend"
    if (-not (Test-Path -LiteralPath (Join-Path $Root "node_modules"))) {
        Invoke-Npm @("ci")
    }
    if (-not $SkipLint) {
        # 打包用 lint:package 配置：仅放行“声明了但未使用”类规则，其他 error 照常中断
        Invoke-Npm @("run", "lint:package")
    }
    Invoke-Npm @("run", "build")
}

if (-not (Test-Path -LiteralPath (Join-Path $DistDir "index.html"))) {
    throw "dist/index.html not found. Run 'npm run build' first."
}

# ---------- 2. 组装发布目录（暂存到系统临时目录，避免污染仓库） ----------
$Stage = Join-Path $env:TEMP ("maic-release-" + [guid]::NewGuid().ToString("N"))
Write-Step "Assemble release directory: $Stage"
New-Item -ItemType Directory -Path $Stage -Force | Out-Null

try {
    Copy-Tree -Source $DistDir -Destination (Join-Path $Stage "dist")
    Copy-Tree -Source $DeployDir -Destination (Join-Path $Stage "deploy")
    Copy-Tree -Source $ServerDir -Destination (Join-Path $Stage "server") `
        -ExcludeDirs @("__pycache__", ".venv", "venv", "outputs", "resource", ".pytest_cache", ".mypy_cache", ".ruff_cache") `
        -ExcludeFiles @(".env", "*.pyc", "*.pyo", "*.log")

    # ---------- 3. 压缩到 projectList/ ----------
    Write-Step "Create zip: $ZipPath"
    if (-not (Test-Path -LiteralPath $OutputDir)) {
        New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
    }
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }

    Compress-Archive -Path (Join-Path $Stage "*") -DestinationPath $ZipPath -CompressionLevel Optimal
    if (-not (Test-Path -LiteralPath $ZipPath)) { throw "Failed to create zip: $ZipPath" }
}
finally {
    if (Test-Path -LiteralPath $Stage) { Remove-Item -LiteralPath $Stage -Recurse -Force }
}

# ---------- 4. 结果 ----------
$sizeMb = [math]::Round((Get-Item -LiteralPath $ZipPath).Length / 1MB, 2)
Write-Host ""
Write-Host "Package ready" -ForegroundColor Green
Write-Host "  File : $ZipPath"
Write-Host "  Size : $sizeMb MB"
Write-Host "  Root : dist/  server/  deploy/"
