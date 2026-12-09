#!/bin/sh
# Установка и обновление Бормотографа в Linux и macOS:
#   curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
# Ставит uv (если его нет), утилиту bormo с PyPI и модели (около 320 МБ).
# Параметры передаются в `bormo setup`, например `sh -s -- --speakers`.
# Определённая версия - переменная BORMO_VERSION, по умолчанию последняя.
set -eu

PACKAGE="bormotograf${BORMO_VERSION:+==$BORMO_VERSION}"

if ! command -v uv >/dev/null 2>&1; then
    echo "ставлю uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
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
# --refresh-package: список версий с PyPI заново, а не из кэша uv (иначе - старая версия).
# </dev/null: при `curl ... | sh` скрипт идёт через stdin, команды не должны его читать
uv tool install --force --python 3.13 --refresh-package bormotograf "$PACKAGE" </dev/null
PATH="$(uv tool dir --bin):$PATH"

bormo setup "$@" </dev/null
echo "готово: $(bormo --version 2>/dev/null || echo "$PACKAGE"), справка - bormo --help"
