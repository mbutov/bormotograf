# Установка bormo в Windows (PowerShell):
#   irm https://mbutov.github.io/bormotograf/install.ps1 | iex
# Ставит uv (если его нет), утилиту bormo и модели (около 320 МБ).
$ErrorActionPreference = "Stop"

$repo = if ($env:BORMO_REPO) { $env:BORMO_REPO } else { "git+https://github.com/mbutov/bormotograf" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "ставлю uv"
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "ставлю bormo из $repo"
uv tool install --force $repo
$env:Path = "$(uv tool dir --bin);$env:Path"

bormo setup
Write-Host "готово: bormo --help"
