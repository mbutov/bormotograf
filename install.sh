#!/bin/sh
# Установка и обновление Бормотографа в Linux и macOS:
#   curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
# Ставит uv (если его нет, закреплённой версии), утилиту bormo с PyPI и модели (около 320 МБ).
# Параметры передаются в `bormo setup`, например `sh -s -- --speakers` или `sh -s -- --full` (всё).
# Определённая версия - переменная BORMO_VERSION, по умолчанию последняя.
# Если каталога команд uv нет в PATH, добавляет его в настройки оболочки
# (uv tool update-shell); BORMO_NO_MODIFY_PATH=1 - не трогать, только сказать.
set -eu

PACKAGE="bormotograf${BORMO_VERSION:+==$BORMO_VERSION}"
# uv, если его нет, - этой версии: её установщик сверяется по SHA-256, а он
# сам проверяет архив uv по своей контрольной сумме. Новая версия - обе
# строки, сумма - sha256sum https://astral.sh/uv/ВЕРСИЯ/install.sh
UV_VERSION=0.13.17
UV_INSTALLER_SHA256=36f357cce9558b7679f91d20c67afb0f8d48f5d782c377683ce72bf85f1142bc
USER_PATH="$PATH"  # PATH пользователя: ниже скрипт дополняет свой

if ! command -v uv >/dev/null 2>&1; then
    echo "ставлю uv $UV_VERSION"
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    curl -fsSL -o "$TMP/uv-install.sh" "https://astral.sh/uv/$UV_VERSION/install.sh"
    SUM="$({ sha256sum "$TMP/uv-install.sh" 2>/dev/null || shasum -a 256 "$TMP/uv-install.sh"; } | cut -d' ' -f1)"
    if [ "$SUM" != "$UV_INSTALLER_SHA256" ]; then
        echo "установщик uv $UV_VERSION не совпал с контрольной суммой: поставьте uv сами (https://docs.astral.sh/uv/) и повторите" >&2
        exit 1
    fi
    sh "$TMP/uv-install.sh" </dev/null
    # куда его поставил установщик uv: UV_INSTALL_DIR, XDG_BIN_HOME или ~/.local/bin
    PATH="${UV_INSTALL_DIR:+$UV_INSTALL_DIR:}${XDG_BIN_HOME:+$XDG_BIN_HOME:}$HOME/.local/bin:$PATH"
    if ! command -v uv >/dev/null 2>&1; then
        echo "uv не установился: поставьте его менеджером пакетов (https://docs.astral.sh/uv/) и повторите"
        exit 1
    fi
fi

# сертификаты системы: за прокси компании PyPI открывается только с ними
if uv help 2>/dev/null | grep -q -- --system-certs; then
    export UV_SYSTEM_CERTS=1
else
    export UV_NATIVE_TLS=1
fi

# фоновый процесс прежней версии остановить: новая запустит свой
if command -v bormo >/dev/null 2>&1; then
    bormo serve --stop >/dev/null 2>&1 </dev/null || true
fi

echo "ставлю $PACKAGE"
# Python 3.13: для самого нового, который uv скачал бы без Python в системе,
# у sherpa-onnx может не быть готового пакета.
# --refresh-package: список версий с PyPI заново, а не из кэша uv (иначе - старая версия),
# и у помощника bormotograf-native: он закреплён точной версией и выходит вместе с bormo.
# </dev/null: при `curl ... | sh` скрипт идёт через stdin, команды не должны его читать
uv tool install --force --python 3.13 --refresh-package bormotograf --refresh-package bormotograf-native \
    "$PACKAGE" </dev/null
PATH="$(uv tool dir --bin):$PATH"

bormo setup "$@" </dev/null
echo "готово: $(bormo --version 2>/dev/null || echo "$PACKAGE"), справка - bormo --help"

# без каталога команд uv в PATH bormo в новом терминале не найдётся
BIN="$(uv tool dir --bin)"
case ":$USER_PATH:" in
    *":$BIN:"* | *":$BIN/:"*) ;;
    *)
        UV="$(command -v uv)"
        if [ -z "${BORMO_NO_MODIFY_PATH:-}" ] &&
            { OUT="$(PATH="$USER_PATH" "$UV" tool update-shell </dev/null 2>&1)" ||
                echo "$OUT" | grep -q "already up-to-date"; }; then
            echo "каталог $BIN добавлен в PATH: bormo заработает в новом терминале"
        else
            echo "каталога $BIN нет в PATH: добавьте его в настройки оболочки или выполните uv tool update-shell"
        fi
        ;;
esac
