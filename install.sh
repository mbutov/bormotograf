#!/bin/sh
# Установка bormo в Linux и macOS:
#   curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
# Ставит uv (если его нет), утилиту bormo и модели (около 320 МБ).
# Параметры передаются в `bormo setup`, например `sh -s -- --speakers`.
set -eu

REPO="${BORMO_REPO:-git+https://github.com/mbutov/bormotograf}"

if ! command -v uv >/dev/null 2>&1; then
    echo "ставлю uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
fi

echo "ставлю bormo из $REPO"
uv tool install --force "$REPO"
PATH="$(uv tool dir --bin):$PATH"

bormo setup "$@"
echo "готово: bormo --help"
