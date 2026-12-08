#!/bin/sh
# Builds mintclip_<version>_all.deb from ../mintclip.py
# Usage: ./packaging/build-deb.sh        (run from the repo root)
set -eu

VERSION="1.0.0"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG="$ROOT/build/mintclip_${VERSION}_all"

rm -rf "$ROOT/build"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/applications" "$PKG/etc/xdg/autostart"

install -m 755 "$ROOT/mintclip.py" "$PKG/usr/bin/mintclip"

cat > "$PKG/DEBIAN/control" <<CONTROL
Package: mintclip
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Depends: python3, python3-gi, gir1.2-gtk-3.0, gir1.2-gdkpixbuf-2.0
Recommends: xdotool, gir1.2-xapp-1.0
Maintainer: MintClip authors <noreply@example.com>
Description: Clipboard history manager for Linux Mint Cinnamon
 Keeps a searchable history of copied text and images, with pinning,
 a tray icon and a global shortcut (Ctrl+Alt+V by default).
CONTROL

cat > "$PKG/usr/share/applications/mintclip.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=MintClip
Comment=Clipboard history manager
Exec=/usr/bin/mintclip --show
Icon=edit-paste
Categories=Utility;
DESKTOP

cat > "$PKG/etc/xdg/autostart/mintclip.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=MintClip
Comment=Clipboard history manager
Exec=/usr/bin/mintclip
Icon=edit-paste
X-GNOME-Autostart-enabled=true
DESKTOP

dpkg-deb --build --root-owner-group "$PKG" "$ROOT/build/mintclip_${VERSION}_all.deb"
echo "Built: build/mintclip_${VERSION}_all.deb"
echo "Install with: sudo apt install ./build/mintclip_${VERSION}_all.deb"
