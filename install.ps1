# Установка и обновление Бормотографа в Windows (PowerShell):
#   irm https://mbutov.github.io/bormotograf/install.ps1 | iex
# Ставит uv (если его нет, закреплённой версии), утилиту bormo с PyPI и модели (около 320 МБ).
# Определённая версия - переменная BORMO_VERSION, по умолчанию последняя.
# Ключи bormo setup - переменная BORMO_SETUP, например "--full" (всё) или "--speakers".
# Если каталога команд uv нет в PATH пользователя, добавляет его
# (uv tool update-shell); BORMO_NO_MODIFY_PATH=1 - не трогать, только сказать.
# irm | iex выполняет скрипт в области окна пользователя: всё - в блоке, иначе
# $ErrorActionPreference = "Stop", функция Say и переменные остались бы в его окне (#156)
& {
    $ErrorActionPreference = "Stop"

    # GitHub Pages отдаёт файл без кодировки, и irm в Windows PowerShell 5.1 читает
    # его как Latin-1: русские сообщения пришли бы кракозябрами. Тогда в строке
    # "ё" два символа, и сообщения перекодируются обратно в UTF-8.
    $latin1 = "ё".Length -ne 1
    # $value (путь, может быть с русскими буквами) подставляется в {0} после перекодировки
    function Say($text, $value) {
        if ($latin1) { $text = [Text.Encoding]::UTF8.GetString([Text.Encoding]::GetEncoding(28591).GetBytes($text)) }
        if ($null -ne $value) { $text = $text -f $value }
        Write-Host $text
    }

    $package = if ($env:BORMO_VERSION) { "bormotograf==$env:BORMO_VERSION" } else { "bormotograf" }

    # uv, если его нет, - этой версии, установщик uv сверяется по SHA-256. Новая версия - обе
    # строки, сумма - (Get-FileHash install.ps1).Hash для https://astral.sh/uv/ВЕРСИЯ/install.ps1
    $uvVersion = "0.13.17"
    $uvInstallerSha256 = "41a22c3abfb499b2b8ab2949343e2cf06e8f6788f304490a7268909be5b51642"

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Say "ставлю uv $uvVersion"
        $uvInstaller = Join-Path ([IO.Path]::GetTempPath()) ("uv-install-" + [Guid]::NewGuid() + ".ps1")
        Invoke-WebRequest -UseBasicParsing -Uri "https://astral.sh/uv/$uvVersion/install.ps1" -OutFile $uvInstaller
        if ((Get-FileHash -Algorithm SHA256 $uvInstaller).Hash -ne $uvInstallerSha256) {
            Remove-Item $uvInstaller
            Say "установщик uv $uvVersion не совпал с контрольной суммой: поставьте uv сами (winget install astral-sh.uv) и повторите"
            throw "uv installer checksum mismatch"
        }
        powershell -ExecutionPolicy ByPass -File $uvInstaller
        Remove-Item $uvInstaller
        # куда его поставил установщик uv: UV_INSTALL_DIR, XDG_BIN_HOME или ~\.local\bin
        # @(...) снаружи: один найденный каталог без него - строка, и "+" склеил бы её с PATH без ";"
        $dirs = @(@($env:UV_INSTALL_DIR, $env:XDG_BIN_HOME, "$env:USERPROFILE\.local\bin") | Where-Object { $_ })
        $env:Path = (($dirs + $env:Path) -join ";")
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            Say "uv не установился: поставьте его (winget install astral-sh.uv) и повторите"
            throw "uv not found"
        }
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
    # --refresh-package: список версий с PyPI заново, а не из кэша uv (иначе - старая версия),
    # и у помощника bormotograf-native: он закреплён точной версией и выходит вместе с bormo.
    uv tool install --force --python 3.13 --refresh-package bormotograf --refresh-package bormotograf-native $package
    # "Stop" не останавливает скрипт на коде возврата программы: без проверки дальше шли бы
    # setup прежней версии и "готово"
    if ($LASTEXITCODE) {
        Say "не удалось поставить $package. Если bormo запущен в другом окне (chat, live, record, mcp) - закройте его и повторите."
        throw "uv tool install: exit code $LASTEXITCODE"
    }
    $env:Path = "$(uv tool dir --bin);$env:Path"

    $setup = @(if ($env:BORMO_SETUP) { -split $env:BORMO_SETUP })
    bormo setup @setup
    if ($LASTEXITCODE) { Say "не удалось скачать модели"; throw "bormo setup: exit code $LASTEXITCODE" }
    # try: при $ErrorActionPreference = "Stop" вывод bormo в stderr прервал бы скрипт
    $version = try { bormo --version 2>$null } catch { $null }
    if (-not $version) { $version = $package }
    Say "готово: $version, справка - bormo --help"

    # без каталога команд uv в PATH пользователя bormo в новом окне не найдётся
    $bin = (uv tool dir --bin | Out-String).Trim().TrimEnd("\")
    $saved = @("User", "Machine") | ForEach-Object { [Environment]::GetEnvironmentVariable("Path", $_) -split ";" }
    if (-not ($saved | Where-Object { $_ -and $_.Trim().TrimEnd("\") -ieq $bin })) {
        $added = $false
        if (-not $env:BORMO_NO_MODIFY_PATH) {
            # uv проверяет и PATH этого процесса, а скрипт его дополнил: на время - PATH из реестра
            $uv = (Get-Command uv).Source
            $current = $env:Path
            $env:Path = $saved -join ";"
            # uv пишет и об успехе в stderr: при "Stop" это прервало бы скрипт
            $ErrorActionPreference = "Continue"
            $out = & $uv tool update-shell 2>&1 | Out-String
            $added = ($LASTEXITCODE -eq 0) -or ($out -match "already up-to-date")
            $ErrorActionPreference = "Stop"
            $env:Path = $current
        }
        if ($added) {
            Say "каталог {0} добавлен в PATH: bormo заработает в новом окне" $bin
        } else {
            Say "каталога {0} нет в PATH: добавьте его в PATH пользователя или выполните uv tool update-shell" $bin
        }
    }
}
