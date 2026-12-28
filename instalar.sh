#!/bin/sh
# Instala DevCenterX Files desde esta carpeta (fuente oficial) en el usuario.
# No borra nada: copia el código y el README sobre la instalación, y crea
# el ejecutable y el lanzador solo si faltan. Los respaldos históricos que
# hubiera en la instalación se conservan.
set -eu
BASE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
DEST="$HOME/.local/lib/devcenterx-files"
mkdir -p "$DEST/devcenterx_files" "$HOME/.local/bin" "$HOME/.local/share/applications"
cp -a "$BASE/devcenterx_files/." "$DEST/devcenterx_files/"
cp -a "$BASE/README.md" "$DEST/README.md"
find "$DEST/devcenterx_files" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
if [ ! -x "$HOME/.local/bin/devcenterx-files" ]; then
    cat > "$HOME/.local/bin/devcenterx-files" <<'EOF'
#!/usr/bin/env bash
set -e
APP="$HOME/.local/lib/devcenterx-files"
if [[ ! -d "$APP/devcenterx_files/qml" ]]; then
  echo "DevCenterX Files no está instalado correctamente." >&2
  exit 1
fi
export PYTHONPATH="$APP"
export QT_QUICK_CONTROLS_STYLE="${QT_QUICK_CONTROLS_STYLE:-Basic}"
export QT_QPA_PLATFORM="${DEVCENTERX_FILES_QPA_PLATFORM:-wayland}"
exec /usr/bin/python3 -m devcenterx_files "$@"
EOF
    chmod +x "$HOME/.local/bin/devcenterx-files"
fi
if [ ! -f "$HOME/.local/share/applications/devcenterx-files.desktop" ]; then
    cat > "$HOME/.local/share/applications/devcenterx-files.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=DevCenterX Files
GenericName=Administrador de archivos
Comment=Explorador de archivos de DevCenterX
Exec=$HOME/.local/bin/devcenterx-files %U
TryExec=$HOME/.local/bin/devcenterx-files
Icon=$DEST/devcenterx_files/assets/devcenterx-files.svg
Terminal=false
Categories=System;FileTools;
MimeType=inode/directory;
StartupNotify=true
StartupWMClass=devcenterx-files
Keywords=archivos;carpetas;explorador;files;file manager;
EOF
fi
echo "DevCenterX Files instalado en $DEST"
