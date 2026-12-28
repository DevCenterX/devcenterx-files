#!/bin/sh
set -eu
BASE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export PYTHONPATH="$BASE/deps/usr/lib/python3/dist-packages:$BASE${PYTHONPATH:+:$PYTHONPATH}"
export QT_QUICK_CONTROLS_STYLE="${QT_QUICK_CONTROLS_STYLE:-Basic}"
export QT_QPA_PLATFORM="${DEVCENTERX_FILES_QPA_PLATFORM:-xcb}"
exec python3 -m devcenterx_files "$@"
