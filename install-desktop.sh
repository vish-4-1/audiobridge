#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_PATH="$SCRIPT_DIR/option1-web/desktop-app/static/icon.svg"

mkdir -p "$APP_DIR"

cat > "$APP_DIR/audiobridge-web.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=AudioBridge (Web)
Comment=Stream PC audio to your phone browser via QR code
Exec="$SCRIPT_DIR/option1-web/run.sh"
Icon=$ICON_PATH
Terminal=false
Categories=AudioVideo;Audio;Network;
StartupWMClass=AudioBridge
EOF

cat > "$APP_DIR/audiobridge-native.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=AudioBridge (Native UDP)
Comment=Stream PC audio to the AudioBridge Android app over UDP
Exec="$SCRIPT_DIR/option2-native/desktop-app/run.sh"
Icon=$ICON_PATH
Terminal=false
Categories=AudioVideo;Audio;Network;
StartupWMClass=AudioBridge Native
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

echo "Installed desktop entries in $APP_DIR:"
echo "  - AudioBridge (Web)"
echo "  - AudioBridge (Native UDP)"
