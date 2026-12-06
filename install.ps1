# Установка и обновление Бормотографа в Windows (PowerShell):
#   irm https://mbutov.github.io/bormotograf/install.ps1 | iex
# Ставит uv (если его нет), утилиту bormo с PyPI и модели (около 320 МБ).
# Определённая версия - переменная BORMO_VERSION, по умолчанию последняя.
$ErrorActionPreference = "Stop"

$package = if ($env:BORMO_VERSION) { "bormotograf==$env:BORMO_VERSION" } else { "bormotograf" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "ставлю uv"
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

# сертификаты системы: за прокси компании PyPI открывается только с ними
if ((uv help | Out-String) -match "--system-certs") { $env:UV_SYSTEM_CERTS = "1" } else { $env:UV_NATIVE_TLS = "1" }

Write-Host "ставлю $package"
# Python 3.13: для самого нового, который uv скачал бы без Python в системе,
# у sherpa-onnx может не быть готового пакета.
# --refresh-package: список версий с PyPI заново, а не из кэша uv (иначе - старая версия).
uv tool install --force --python 3.13 --refresh-package bormotograf $package
$env:Path = "$(uv tool dir --bin);$env:Path"

bormo setup
# try: при $ErrorActionPreference = "Stop" вывод bormo в stderr прервал бы скрипт
$version = try { bormo --version 2>$null } catch { $null }
if (-not $version) { $version = $package }
Write-Host "готово: $version, справка - bormo --help"
