# LeanQA installer for Windows PowerShell.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.ps1 | iex"
#
# Native Windows is not tested yet. Docker or WSL are the recommended ways to run LeanQA on Windows.
#
# What it does: installs uv if it is missing (official installer), installs or upgrades the
# `leanqa` command with `uv tool install`, downloads Chromium, and offers to start the panel.
# Running it again upgrades LeanQA.
#
# Environment variables:
#   LEANQA_SOURCE    what to install (default: git+https://github.com/faridmasoum/leanqa)
#   LEANQA_NO_START  set to 1 to skip the "start now?" question

$ErrorActionPreference = "Stop"

$Source = if ($env:LEANQA_SOURCE) { $env:LEANQA_SOURCE } else { "git+https://github.com/faridmasoum/leanqa" }

function Step($Message) { Write-Host ""; Write-Host "==> $Message" }

# 1. uv
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
    Step "Installing uv (https://docs.astral.sh/uv/)"
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uv) { throw "uv was installed but cannot be found. Open a new PowerShell window and run this installer again." }
}
$uvExe = $uv.Source

# 2. LeanQA
Step "Installing LeanQA from $Source"
& $uvExe tool install --force --reinstall --python 3.12 $Source
if ($LASTEXITCODE -ne 0) { throw "uv tool install failed." }

$binDir = (& $uvExe tool dir --bin).Trim()
$leanqa = Join-Path $binDir "leanqa.exe"
if (-not (Test-Path $leanqa)) { throw "the leanqa command was not found in $binDir." }

# 3. Browser
Step "Downloading Chromium for LeanQA (a few hundred MB on disk; the first time takes a while)"
& $leanqa install-browser
if ($LASTEXITCODE -ne 0) { throw "the browser download failed. Run 'leanqa install-browser' to try again." }

$version = (& $leanqa version).Trim()
Write-Host ""
Write-Host "LeanQA $version is installed."
if (-not (($env:Path -split ";") -contains $binDir)) {
    Write-Host ""
    Write-Host "Note: $binDir is not on your PATH yet. Fix it with:  uv tool update-shell   (then open a new window)"
}
Write-Host ""
Write-Host "Start the panel:     leanqa up          (then open http://localhost:7878)"
Write-Host "Test a running app:  leanqa run http://localhost:3000"
Write-Host "Check the setup:     leanqa doctor"
Write-Host "Connect your agent:  leanqa install-mcp   (Claude Code; --client cursor, vscode, codex, gemini, windsurf)"

# 4. Start
if ($env:LEANQA_NO_START -ne "1") {
    $answer = Read-Host "Start LeanQA now? [Y/n]"
    if ($answer -eq "" -or $answer -match "^(y|yes)$") { & $leanqa up }
}
