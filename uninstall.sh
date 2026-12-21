#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_VALUES="$(python3 - "$SCRIPT_DIR/config.json" <<'PY'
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
STATE_DIR="$HOME/.local/share/cutefish-icons-mask"
STATE_FILE="$STATE_DIR/previous-icon-theme"
APPLICATIONS_DIR="$HOME/.local/share/applications"
if [[ -n "${XDG_DATA_HOME:-}" ]]; then
    APPLICATIONS_DIR="$XDG_DATA_HOME/applications"
fi
DESKTOP_BACKUP_DIR="$STATE_DIR/desktop-backups"
APP_ICON_BACKUP_DIR="$HOME/.local/share/cutefish-icons-mask/app-icons"
APP_ICON_ARGS=(
    --applications-dir /Applications
    --backup-dir "$APP_ICON_BACKUP_DIR"
    --user-home "$HOME"
)

set +e
python3 "$SCRIPT_DIR/app_icon_patcher.py" --needs-root-to-restore "${APP_ICON_ARGS[@]}"
NEEDS_ROOT=$?
set -e
if [[ "$NEEDS_ROOT" -eq 0 ]]; then
    sudo -A python3 "$SCRIPT_DIR/app_icon_patcher.py" --restore "${APP_ICON_ARGS[@]}"
elif [[ "$NEEDS_ROOT" -eq 1 ]]; then
    python3 "$SCRIPT_DIR/app_icon_patcher.py" --restore "${APP_ICON_ARGS[@]}"
else
    exit "$NEEDS_ROOT"
fi

previous="Cutefish"
if [[ -f "$STATE_FILE" ]]; then
    previous="$(head -n 1 "$STATE_FILE")"
    rm -f "$STATE_FILE"
fi

gsettings set org.gnome.desktop.interface icon-theme "$previous" 2>/dev/null || true
if [[ -d "$DESKTOP_BACKUP_DIR" ]]; then
    while IFS= read -r -d '' backup; do
        relative="${backup#"$DESKTOP_BACKUP_DIR"/}"
        target="$APPLICATIONS_DIR/$relative"
        if [[ -f "$backup.generated" ]]; then
            if [[ -f "$target" ]]; then
                expected_hash="$(<"$backup.generated")"
                actual_hash="$(sha256sum "$target" | cut -d ' ' -f 1)"
                if [[ "$actual_hash" == "$expected_hash" ]]; then
                    rm -f -- "$target"
                else
                    echo "Preserving modified desktop override: $target" >&2
                fi
            fi
            rm -f -- "$backup.generated"
        else
            mkdir -p "$(dirname "$target")"
            cp -p "$backup" "$target"
        fi
    done < <(find "$DESKTOP_BACKUP_DIR" -type f -name '*.desktop' -print0)
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database "$APPLICATIONS_DIR"
    fi
fi
rm -rf -- "$THEME_DIR"
rm -rf -- "$STATE_DIR"
gtk4-update-icon-cache -f "$HOME/.local/share/icons/Cutefish" 2>/dev/null || true
echo "Restored icon theme: $previous (removed $THEME_NAME)"
