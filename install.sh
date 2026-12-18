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

python3 - "$CONFIG_FILE" "$STATE_DIR" <<'PY'
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

config_path, state_dir = map(Path, sys.argv[1:])
overrides = json.loads(config_path.read_text(encoding="utf-8")).get(
    "desktop_icon_overrides", {}
)
applications_dir = Path.home() / ".local/share/applications"
backup_dir = state_dir / "desktop-backups"
changed = False

for filename, icon_name in overrides.items():
    if Path(filename).name != filename or not re.fullmatch(
        r"[A-Za-z0-9._-]+", icon_name
    ):
        raise SystemExit(f"Invalid desktop icon override: {filename!r} -> {icon_name!r}")
    desktop = applications_dir / filename
    if not desktop.is_file():
        continue

    contents = desktop.read_text(encoding="utf-8")
    entry = re.search(
        r"(?ms)^\[Desktop Entry\]\s*\n(.*?)(?=^\[|\Z)",
        contents,
    )
    icon = re.search(r"(?m)^Icon=(.*)$", entry.group(1)) if entry else None
    if entry is None or icon is None:
        raise SystemExit(f"No Icon entry found in [Desktop Entry] of {desktop}")
    if icon.group(1).strip() == icon_name:
        continue

    backup = backup_dir / filename
    backup_dir.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        shutil.copy2(desktop, backup)
    updated = contents[: entry.start(1)] + re.sub(
        r"(?m)^Icon=.*$",
        f"Icon={icon_name}",
        entry.group(1),
        count=1,
    ) + contents[entry.end(1) :]

    mode = stat.S_IMODE(desktop.stat().st_mode)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=desktop.parent, delete=False
    ) as stream:
        temp_path = Path(stream.name)
        stream.write(updated)
    os.chmod(temp_path, mode)
    os.replace(temp_path, desktop)
    changed = True

if changed:
    print("Updated configured user-local desktop entries.")
PY
if [[ -d "$STATE_DIR/desktop-backups" ]] && command -v update-desktop-database >/dev/null; then
    update-desktop-database "$HOME/.local/share/applications"
fi

gtk4-update-icon-cache -f "$THEME_DIR" 2>/dev/null || true
gsettings set org.gnome.desktop.interface icon-theme "$THEME_NAME"
echo "Installed $THEME_NAME."
echo "Preview: $PREVIEW_DIR/comparison.png"
