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
gtk4-update-icon-cache -f "$THEME_DIR" 2>/dev/null || true
gsettings set org.gnome.desktop.interface icon-theme "$THEME_NAME" 2>/dev/null || true
