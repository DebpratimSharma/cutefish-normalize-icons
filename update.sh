#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/config.json"
CONFIG_VALUES="$(python3 - "$CONFIG_FILE" <<'PY'
import json
import os
import sys
from pathlib import Path

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(config["theme_name"])
print(Path(os.path.expandvars(os.path.expanduser(config["output_dir"]))).resolve())
PY
)"
mapfile -t CONFIG_VALUES <<< "$CONFIG_VALUES"
THEME_NAME="${CONFIG_VALUES[0]}"
THEME_DIR="${CONFIG_VALUES[1]}"
python3 "$SCRIPT_DIR/icon_normalizer.py" --config "$CONFIG_FILE"
python3 "$SCRIPT_DIR/icon_normalizer.py" --config "$CONFIG_FILE" --patch-desktop-entries
APP_ICON_BACKUP_DIR="$HOME/.local/share/cutefish-icons-mask/app-icons"
mkdir -p "$APP_ICON_BACKUP_DIR"
APP_ICON_ARGS=(
    --config "$CONFIG_FILE"
    --backup-dir "$APP_ICON_BACKUP_DIR"
    --user-home "$HOME"
)
set +e
python3 "$SCRIPT_DIR/app_icon_patcher.py" --needs-root "${APP_ICON_ARGS[@]}"
NEEDS_ROOT=$?
set -e
if [[ "$NEEDS_ROOT" -eq 0 ]]; then
    sudo -A python3 "$SCRIPT_DIR/app_icon_patcher.py" --apply "${APP_ICON_ARGS[@]}"
elif [[ "$NEEDS_ROOT" -eq 1 ]]; then
    python3 "$SCRIPT_DIR/app_icon_patcher.py" --apply "${APP_ICON_ARGS[@]}"
else
    exit "$NEEDS_ROOT"
fi
gtk4-update-icon-cache -f "$THEME_DIR" 2>/dev/null || true
gsettings set org.gnome.desktop.interface icon-theme "$THEME_NAME" 2>/dev/null || true
