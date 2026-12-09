# Установка и обновление Бормотографа в Windows (PowerShell):
#   irm https://mbutov.github.io/bormotograf/install.ps1 | iex
# Ставит uv (если его нет), утилиту bormo с PyPI и модели (около 320 МБ).
# Определённая версия - переменная BORMO_VERSION, по умолчанию последняя.
$ErrorActionPreference = "Stop"

# GitHub Pages отдаёт файл без кодировки, и irm в Windows PowerShell 5.1 читает
# его как Latin-1: русские сообщения пришли бы кракозябрами. Тогда в строке
# "ё" два символа, и сообщения перекодируются обратно в UTF-8.
$latin1 = "ё".Length -ne 1
function Say($text) {
    if ($latin1) { $text = [Text.Encoding]::UTF8.GetString([Text.Encoding]::GetEncoding(28591).GetBytes($text)) }
    Write-Host $text
}

$package = if ($env:BORMO_VERSION) { "bormotograf==$env:BORMO_VERSION" } else { "bormotograf" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say "ставлю uv"
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

# сертификаты системы: за прокси компании PyPI открывается только с ними
if ((uv help | Out-String) -match "--system-certs") { $env:UV_SYSTEM_CERTS = "1" } else { $env:UV_NATIVE_TLS = "1" }

# Работающий фоновый процесс держит файлы окружения: uv не смог бы их заменить и оставил бы
# установку сломанной. Остановить его; bormo chat, live и mcp в других окнах закрыть самому.
if (Get-Command bormo -ErrorAction SilentlyContinue) {
    try { bormo serve --stop 2>$null | Out-Null } catch { }
}

Say "ставлю $package"
# Python 3.13: для самого нового, который uv скачал бы без Python в системе,
# у sherpa-onnx может не быть готового пакета.
# --refresh-package: список версий с PyPI заново, а не из кэша uv (иначе - старая версия).
uv tool install --force --python 3.13 --refresh-package bormotograf $package
# "Stop" не останавливает скрипт на коде возврата программы: без проверки дальше шли бы
# setup прежней версии и "готово"
if ($LASTEXITCODE) {
    Say "не удалось поставить $package. Если bormo запущен в другом окне (chat, live, record, mcp) - закройте его и повторите."
    throw "uv tool install: exit code $LASTEXITCODE"
}
$env:Path = "$(uv tool dir --bin);$env:Path"

bormo setup
if ($LASTEXITCODE) { Say "не удалось скачать модели"; throw "bormo setup: exit code $LASTEXITCODE" }
# try: при $ErrorActionPreference = "Stop" вывод bormo в stderr прервал бы скрипт
$version = try { bormo --version 2>$null } catch { $null }
if (-not $version) { $version = $package }
Say "готово: $version, справка - bormo --help"
