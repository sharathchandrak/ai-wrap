<#
.SYNOPSIS
Bootstrap installer for ai-wrap on Windows 10/11 (PowerShell 5.1+).
.EXAMPLE
irm https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.ps1 | iex
#>
param(
    [switch]$WithProxy,
    [switch]$FromGit,
    [string[]]$SetupArgs = @()
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Error "git is required. Install Git first: winget install --exact --id Git.Git"
    exit 1
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Python package & tool runner)..." -ForegroundColor Cyan
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $uvBin = Join-Path $env:USERPROFILE ".local\bin"
    if (Test-Path $uvBin) {
        $env:PATH = "$uvBin;$env:PATH"
    }
}

$pkg = if ($WithProxy) { "ai-wrap[proxy]" } else { "ai-wrap" }
if ($FromGit) {
    $pkg = if ($WithProxy) {
        "ai-wrap[proxy] @ git+https://github.com/sharathchandrak/ai-wrap.git"
    } else {
        "git+https://github.com/sharathchandrak/ai-wrap.git"
    }
}

Write-Host "Installing $pkg via uv..." -ForegroundColor Cyan
uv tool install --upgrade $pkg
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running ai-wrap setup..." -ForegroundColor Cyan
& ai-wrap setup @SetupArgs
exit $LASTEXITCODE
