#!/usr/bin/env bash
# Supersonic Client installer (CachyOS / Arch Linux)
set -euo pipefail

REPO="sabikmahmud772-max/Supersonic-client"
APP="supersonic-client"
APPIMAGE_URL="https://github.com/${REPO}/releases/download/linux-latest/${APP}-linux.AppImage"
ICON_URL="https://raw.githubusercontent.com/${REPO}/main/1000084689.png"

BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
TARGET="$BIN_DIR/$APP.AppImage"

uninstall() {
  rm -f "$TARGET" "$APP_DIR/$APP.desktop" "$ICON_DIR/$APP.png"
  command -v update-desktop-database >/dev/null && update-desktop-database "$APP_DIR" || true
  echo "✔ $APP has been uninstalled."
  exit 0
}

[[ "${1:-}" == "--uninstall" ]] && uninstall

# Install curl via pacman if it's missing
if ! command -v curl >/dev/null 2>&1; then
  echo "curl not found, installing it (sudo required)..."
  sudo pacman -S --needed --noconfirm curl
fi

# AppImages need libfuse2; Arch/CachyOS does not install it by default
if ! ldconfig -p 2>/dev/null | grep -q 'libfuse\.so\.2'; then
  echo "libfuse2 not found, installing fuse2 (sudo required)..."
  sudo pacman -S --needed --noconfirm fuse2
fi

mkdir -p "$BIN_DIR" "$APP_DIR" "$ICON_DIR"

# Remove any old copy so you always get the newest build
rm -f "$TARGET"

echo "→ Downloading AppImage..."
if ! curl -fL --progress-bar -H "Cache-Control: no-cache" "$APPIMAGE_URL" -o "$TARGET"; then
  echo "✘ Download failed. Check that the GitHub Actions workflow ran successfully:"
  echo "  https://github.com/${REPO}/actions"
  rm -f "$TARGET"
  exit 1
fi
chmod +x "$TARGET"

echo "→ Downloading icon..."
curl -fsSL "$ICON_URL" -o "$ICON_DIR/$APP.png" || echo "  (icon not found, skipping)"

cat > "$APP_DIR/$APP.desktop" <<DESK
[Desktop Entry]
Name=Supersonic Client
Comment=Hyper optimized Minecraft Launcher
Exec=$TARGET
Icon=$ICON_DIR/$APP.png
Terminal=false
Type=Application
Categories=Game;
DESK

command -v update-desktop-database >/dev/null && update-desktop-database "$APP_DIR" || true

echo "✔ Done! Look for 'Supersonic Client' in your app menu."
echo "ℹ If it does not open, run it from a terminal to see the error: $TARGET"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "ℹ $BIN_DIR is not in your PATH; use the full path to run it from a terminal." ;;
esac
