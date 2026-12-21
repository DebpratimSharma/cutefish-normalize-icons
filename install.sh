#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/config.json"
STATE_DIR="$HOME/.local/share/cutefish-icons-mask"
STATE_FILE="$STATE_DIR/previous-icon-theme"

for command in python3 rsvg-convert gtk4-update-icon-cache gsettings; do
    command -v "$command" >/dev/null || { echo "Missing prerequisite: $command" >&2; exit 1; }
done

CONFIG_VALUES="$(python3 - "$CONFIG_FILE" <<'PY'
import json
import os
import sys
from pathlib import Path

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(config["theme_name"])
print(Path(os.path.expandvars(os.path.expanduser(config["output_dir"]))).resolve())
print(Path(os.path.expandvars(os.path.expanduser(config["preview_dir"]))).resolve())
PY
)"
mapfile -t CONFIG_VALUES <<< "$CONFIG_VALUES"
THEME_NAME="${CONFIG_VALUES[0]}"
THEME_DIR="${CONFIG_VALUES[1]}"
PREVIEW_DIR="${CONFIG_VALUES[2]}"

python3 - <<'PY'
try:
    from PIL import Image
    print("Pillow available")
except ImportError as exc:
    raise SystemExit("Missing prerequisite: python3-pil")
PY

mkdir -p "$STATE_DIR"
if [[ ! -f "$STATE_FILE" ]]; then
    gsettings get org.gnome.desktop.interface icon-theme 2>/dev/null | tr -d "'" > "$STATE_FILE" || printf 'Cutefish\n' > "$STATE_FILE"
fi

if [[ "${1:-}" == "--preview" || "${1:-}" == "--preview-only" ]]; then
    "$SCRIPT_DIR/preview.sh"
    exit 0
fi

"$SCRIPT_DIR/preview.sh"
"$SCRIPT_DIR/update.sh"
python3 "$SCRIPT_DIR/icon_normalizer.py" --config "$CONFIG_FILE" --validate

gtk4-update-icon-cache -f "$THEME_DIR" 2>/dev/null || true
gsettings set org.gnome.desktop.interface icon-theme "$THEME_NAME"
echo "Installed $THEME_NAME."
echo "Preview: $PREVIEW_DIR/comparison.png"
