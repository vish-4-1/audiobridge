#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
REQ_FILE="$SCRIPT_DIR/requirements.txt"
APP_ENTRY="$SCRIPT_DIR/desktop-app/main.py"

if ! command -v pactl >/dev/null 2>&1; then
  echo "Error: 'pactl' not found. On Arch Linux, install: sudo pacman -S libpulse pipewire-pulse" >&2
  exit 1
fi

if ! command -v parec >/dev/null 2>&1 && ! command -v pw-cat >/dev/null 2>&1; then
  echo "Error: neither 'parec' nor 'pw-cat' was found. Install pipewire-pulse or pipewire-audio." >&2
  exit 1
fi

has_deps() {
  "$1" -c "import fastapi, uvicorn, websockets, qrcode, PIL, PyQt6" >/dev/null 2>&1
}

PYTHON_BIN=""
if [[ -x "$VENV_DIR/bin/python" ]] && has_deps "$VENV_DIR/bin/python"; then
  PYTHON_BIN="$VENV_DIR/bin/python"
elif command -v python3 >/dev/null 2>&1 && has_deps python3; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Setting up local virtual environment in $VENV_DIR..."
  python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install -r "$REQ_FILE"
  PYTHON_BIN="$VENV_DIR/bin/python"
fi

exec "$PYTHON_BIN" "$APP_ENTRY" "$@"

