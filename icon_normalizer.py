#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import configparser
import colorsys
import functools
import hashlib
import io
import json
import logging
import math
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFilter


LOG = logging.getLogger("cutefish-icon-mask")
RENDERING_VERSION = 10
GRADIENT_FALLBACK_COLOR = (22, 24, 6)
NEAR_COLOR_DISTANCE = 64
ICON_SUFFIXES = (
    ".svg",
    ".png",
    ".xpm",
    ".webp",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".gif",
    ".ico",
    ".tif",
    ".tiff",
)


def is_kdeconnect_icon(name: str) -> bool:
    normalized = name.lower().replace("-", "").replace("_", "").replace(".", "")
    return "kdeconnect" in normalized


def expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path))).resolve()


@dataclass(frozen=True)
class Config:
    theme_name: str
    output_resolution: int
    superellipse_exponent: float
    mask_supersampling: int
    internal_padding: float
    full_bleed_scale: float
    glyph_scale: float
    tile_inset: float
    shadow_opacity: float
    shadow_blur: float
    shadow_offset_y: float
    background: str
    png_quality: int
    launchpad_size: int
    fixed_sizes: tuple[int, ...]
    output_dir: Path
    base_theme: str
    preview_dir: Path
    preview_limit: int
    custom_icons: dict[str, Path]
    desktop_icon_overrides: dict[str, str]

    @classmethod
    def load(cls, path: Path) -> "Config":
        config_path = path.resolve()
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        custom_icon_values = raw.get("custom_icons", {})
        desktop_override_values = raw.get("desktop_icon_overrides", {})
        if not isinstance(custom_icon_values, dict):
            raise ValueError("'custom_icons' must be a mapping of icon names to paths")
        if not isinstance(desktop_override_values, dict):
            raise ValueError(
                "'desktop_icon_overrides' must map user desktop filenames to icon names"
            )
        custom_icons: dict[str, Path] = {}
        for name, value in custom_icon_values.items():
            icon_path = Path(os.path.expandvars(os.path.expanduser(str(value))))
            custom_icons[str(name)] = (
                icon_path.resolve()
                if icon_path.is_absolute()
                else (config_path.parent / icon_path).resolve()
            )
        return cls(
            theme_name=str(raw["theme_name"]),
            output_resolution=int(raw["output_resolution"]),
            superellipse_exponent=float(raw["superellipse_exponent"]),
            mask_supersampling=int(raw["mask_supersampling"]),
            internal_padding=float(raw["internal_padding"]),
            full_bleed_scale=float(raw["full_bleed_scale"]),
            glyph_scale=float(raw["glyph_scale"]),
            tile_inset=float(raw["tile_inset"]),
            shadow_opacity=float(raw["shadow_opacity"]),
            shadow_blur=float(raw["shadow_blur"]),
            shadow_offset_y=float(raw["shadow_offset_y"]),
            background=str(raw["background"]),
            png_quality=int(raw["png_quality"]),
            launchpad_size=int(raw["launchpad_size"]),
            fixed_sizes=tuple(sorted(set(int(v) for v in raw["fixed_sizes"]))),
            output_dir=expand(str(raw["output_dir"])),
            base_theme=str(raw["base_theme"]),
            preview_dir=expand(str(raw["preview_dir"])),
            preview_limit=int(raw["preview_limit"]),
            custom_icons=custom_icons,
            desktop_icon_overrides={
                str(filename): str(icon_name)
                for filename, icon_name in desktop_override_values.items()
            },
        )


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def desktop_dirs() -> list[Path]:
    dirs: list[Path] = []
    data_home = expand(os.environ.get("XDG_DATA_HOME", "~/.local/share"))
    dirs.append(data_home / "applications")
    data_dirs = os.environ.get(
        "XDG_DATA_DIRS",
        "/var/lib/flatpak/exports/share:/var/lib/snapd/desktop:/usr/local/share:/usr/share",
    ).split(":")
    dirs.extend(Path(p) / "applications" for p in data_dirs)
    dirs.append(Path("/var/lib/flatpak/exports/share/applications"))
    dirs.append(Path("/var/lib/snapd/desktop/applications"))
    dirs.append(data_home / "flatpak/exports/share/applications")
    return list(dict.fromkeys(p for p in dirs if p.exists()))


def discover_macos_app_icons(applications_dir: Path) -> dict[str, Path]:
    icons: dict[str, Path] = {}
    if not applications_dir.is_dir():
        return icons

    for app_bundle in sorted(applications_dir.glob("*.app")):
        info_path = app_bundle / "Contents" / "Info.plist"
        try:
            with info_path.open("rb") as stream:
                metadata = plistlib.load(stream)
        except (OSError, plistlib.InvalidFileException, ValueError) as exc:
            LOG.warning("Cannot read macOS app metadata %s: %s", info_path, exc)
            continue
        if not isinstance(metadata, dict):
            LOG.warning("Invalid macOS app metadata in %s", info_path)
            continue

        bundle_id = metadata.get("CFBundleIdentifier")
        icon_name = metadata.get("CFBundleIconFile") or metadata.get(
            "CFBundleIconName"
        )
        if not isinstance(bundle_id, str) or not bundle_id.strip():
            LOG.warning("Missing CFBundleIdentifier in %s", info_path)
            continue
        if not isinstance(icon_name, str) or not icon_name.strip():
            LOG.warning("Missing CFBundleIconFile/CFBundleIconName in %s", info_path)
            continue

        icon_filename = Path(icon_name)
        if icon_filename.is_absolute() or ".." in icon_filename.parts:
            LOG.warning("Invalid macOS app icon path in %s: %s", info_path, icon_name)
            continue

        resources = app_bundle / "Contents" / "Resources"
        candidates = (
            (resources / icon_filename,)
            if icon_filename.suffix
            else (resources / f"{icon_name}.icns", resources / icon_filename)
        )
        icon_path = next((candidate for candidate in candidates if candidate.is_file()), None)
        if icon_path is None:
            LOG.warning("Cannot find macOS app icon for %s in %s", bundle_id, resources)
            continue
        icons[bundle_id.strip()] = icon_path.resolve()

    return icons


def original_macos_icon_path(icon_path: Path) -> Path:
    manifest_path = (
        expand("~/.local/share")
        / "cutefish-icons-mask"
        / "app-icons"
        / "manifest.json"
    )
    if not manifest_path.is_file():
        return icon_path
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        LOG.warning("Cannot read app icon backup manifest %s: %s", manifest_path, exc)
        return icon_path

    records = manifest.get("icons") if isinstance(manifest, dict) else None
    record = records.get(str(icon_path)) if isinstance(records, dict) else None
    if not isinstance(record, dict):
        return icon_path
    backup_path = Path(str(record.get("backup", "")))
    try:
        valid_backup = (
            backup_path.is_file()
            and not backup_path.is_symlink()
            and file_hash(icon_path) == record.get("patched_hash")
            and file_hash(backup_path) == record.get("original_hash")
        )
    except OSError:
        valid_backup = False
    if not valid_backup:
        return icon_path
    return backup_path


def icon_data_dirs() -> list[Path]:
    dirs: list[Path] = []
    data_home = expand(os.environ.get("XDG_DATA_HOME", "~/.local/share"))
    dirs.append(data_home / "icons")
    dirs.append(data_home)
    data_dirs = os.environ.get(
        "XDG_DATA_DIRS",
        "/var/lib/flatpak/exports/share:/var/lib/snapd/desktop:/usr/local/share:/usr/share",
    ).split(":")
    dirs.extend(Path(p) / "icons" for p in data_dirs)
    dirs.extend(Path(p) for p in data_dirs)
    dirs.extend([
        Path("/var/lib/flatpak/exports/share/icons"),
        Path("/var/lib/flatpak/exports/share"),
        Path("/var/lib/snapd/desktop/icons"),
        Path("/var/lib/snapd/desktop"),
    ])
    return list(dict.fromkeys(p for p in dirs if p.exists()))


def discover_desktop_icons(
    custom_icons: dict[str, Path] | None = None,
    desktop_icon_overrides: dict[str, str] | None = None,
) -> dict[str, Path]:
    icons: dict[str, Path] = {}
    custom_icons = custom_icons or {}
    desktop_icon_overrides = desktop_icon_overrides or {}
    for desktop_dir in desktop_dirs():
        for path in sorted(desktop_dir.rglob("*.desktop")):
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            try:
                with path.open("r", encoding="utf-8", errors="replace") as stream:
                    parser.read_file(stream)
                section = parser["Desktop Entry"]
                if section.get("Type", "Application").strip() != "Application":
                    continue
                if any(
                    section.get(key, "false").lower() in ("true", "1", "yes")
                    for key in ("NoDisplay", "Hidden")
                ):
                    continue
                icon = section.get("Icon", "").strip()
                if not icon:
                    continue
                output_icon = desktop_icon_overrides.get(path.name, icon)
                custom_source = find_custom_icon(output_icon, custom_icons)
                resolved = custom_source or resolve_icon(icon, custom_icons)
                backup_paths = [
                    expand("~/.local/share/cutefish-icons-mask/desktop-backups")
                    / path.relative_to(desktop_dir),
                ]
                backup_path = next(
                    (candidate for candidate in backup_paths if candidate.is_file()),
                    backup_paths[0],
                )
                if backup_path.is_file():
                    backup_parser = configparser.ConfigParser(interpolation=None)
                    backup_parser.optionxform = str
                    with backup_path.open("r", encoding="utf-8", errors="replace") as stream:
                        backup_parser.read_file(stream)
                    original_icon = backup_parser["Desktop Entry"].get("Icon", "").strip()
                    original_source = (
                        resolve_icon(original_icon, custom_icons)
                        if original_icon and custom_source is None
                        else None
                    )
                    if original_source is not None:
                        resolved = original_source
                if resolved:
                    icons.setdefault(output_icon, resolved)
                    icons.setdefault(path.stem, resolved)
                    desktop_id = path.relative_to(desktop_dir).with_suffix("").as_posix()
                    icons.setdefault(desktop_id.replace("/", "-"), resolved)
                    if dated_icon_for_source(resolved) is not None:
                        icons.setdefault(resolved.stem, resolved)
            except (configparser.Error, KeyError, OSError) as exc:
                LOG.warning("Cannot read %s: %s", path, exc)
    for icon_name, source in custom_icons.items():
        if source.is_file():
            icons.setdefault(icon_name, source.resolve())
        else:
            LOG.warning(
                "Configured custom icon for %s does not exist: %s",
                icon_name,
                source,
            )
    icons.update(
        {
            icon_name: original_macos_icon_path(source)
            for icon_name, source in discover_macos_app_icons(Path("/Applications")).items()
        }
    )
    return icons


def theme_icon_quality(path: Path) -> tuple[int, int]:
    if path.suffix.lower() == ".svg":
        return (2 if "scalable" in path.parts else 1, 0)
    try:
        with Image.open(path) as image:
            return (0, max(image.size))
    except (OSError, ValueError):
        return (-1, 0)


def find_theme_icon(
    theme_root: Path, name: str, suffixes: tuple[str, ...]
) -> Path | None:
    matches = {
        match
        for suffix in suffixes
        for match in theme_root.rglob(name + suffix)
        if match.is_file()
        and "apps" in match.relative_to(theme_root).parts
        and "symbolic" not in match.relative_to(theme_root).parts
    }
    if not matches:
        return None
    ranked_matches = [
        (theme_icon_quality(match), match)
        for match in sorted(matches)
    ]
    valid_matches = [
        (quality, match)
        for quality, match in ranked_matches
        if quality[0] >= 0
    ]
    if not valid_matches:
        for quality, match in ranked_matches:
            if quality[0] < 0:
                LOG.warning("Cannot inspect theme icon %s", match)
        return None
    return max(valid_matches, key=lambda item: item[0])[1].resolve()


def find_custom_icon(
    icon: str, custom_icons: dict[str, Path]
) -> Path | None:
    custom_path = custom_icons.get(icon)
    if custom_path is None and is_kdeconnect_icon(icon):
        custom_path = custom_icons.get("kdeconnect")
    if custom_path is None:
        return None
    if not custom_path.is_file():
        LOG.warning("Configured custom icon for %s does not exist: %s", icon, custom_path)
        return None
    return custom_path.resolve()


def dated_icon_for_source(source: Path) -> Path | None:
    if source.suffix.lower() != ".svg" or source.parent.name != "scalable":
        return None
    candidate = source.parent.parent / "scalable@dated" / source.name
    return candidate.resolve() if candidate.is_file() else None


def dated_icon_content(
    source: Path, tile_inset: float, superellipse_exponent: float
) -> bytes:
    content = source.read_bytes()
    root = ElementTree.fromstring(content)
    view_box = root.get("viewBox", "").replace(",", " ").split()
    if len(view_box) != 4:
        raise ValueError(f"Invalid dated icon viewBox: {source}")
    x, y, width, height = (float(value) for value in view_box)
    if width <= 0 or height <= 0 or not 0 <= tile_inset < 0.5:
        raise ValueError(f"Invalid dated icon dimensions or inset: {source}")

    slots = {
        element.get("id")
        for element in root.iter()
        if element.get("id") in {"weekday", "day", "day-alone"}
    }
    if slots != {"weekday", "day", "day-alone"}:
        raise ValueError(f"Missing date slots in dated icon: {source}")

    target_extent = 1 - 2 * tile_inset
    view_scale = (7 / 8) / target_extent
    view_width = width * view_scale
    view_height = height * view_scale
    adjusted_view_box = (
        x + (width - view_width) / 2,
        y + (height - view_height) / 2,
        view_width,
        view_height,
    )
    root.set("viewBox", " ".join(f"{part:.6g}" for part in adjusted_view_box))

    namespace = root.tag.partition("}")[0] + "}" if "}" in root.tag else ""
    defs = next(
        (element for element in root if element.tag == f"{namespace}defs"),
        None,
    )
    if defs is None:
        defs = ElementTree.Element(f"{namespace}defs")
    else:
        root.remove(defs)
    root.insert(0, defs)

    existing_ids = {element.get("id") for element in root.iter()}
    clip_id = "cutefish-normalized-tile"
    suffix = 1
    while clip_id in existing_ids:
        clip_id = f"cutefish-normalized-tile-{suffix}"
        suffix += 1

    clip = ElementTree.SubElement(
        defs,
        f"{namespace}clipPath",
        {"id": clip_id, "clipPathUnits": "userSpaceOnUse"},
    )
    clip_inset = view_width * tile_inset
    ElementTree.SubElement(
        clip,
        f"{namespace}path",
        {
            "d": superellipse_svg_path(
                view_width,
                clip_inset,
                superellipse_exponent,
                adjusted_view_box[0],
                adjusted_view_box[1],
            )
        },
    )

    group = ElementTree.Element(
        f"{namespace}g", {"clip-path": f"url(#{clip_id})"}
    )
    for element in list(root):
        if element is not defs:
            root.remove(element)
            group.append(element)
    root.insert(1, group)

    ElementTree.register_namespace("", "http://www.w3.org/2000/svg")
    ElementTree.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    return ElementTree.tostring(root, encoding="utf-8")


def resolve_icon(
    icon: str, custom_icons: dict[str, Path] | None = None
) -> Path | None:
    custom_source = find_custom_icon(icon, custom_icons or {})
    if custom_source is not None:
        return custom_source

    candidate = expand(icon)
    if (Path(icon).is_absolute() or "/" in icon) and candidate.is_file():
        resolved = candidate.resolve()
        if "MacTahoe" not in resolved.parts or is_kdeconnect_icon(resolved.name):
            return resolved

    name = icon.rsplit("/", 1)[-1]
    suffixes = ICON_SUFFIXES
    aliases = {
        "accessories-calculator": ("calc",),
        "office-calendar": ("calendar",),
        "accessories-text-editor": ("text-editor",),
        "system-file-manager": ("file-manager",),
        "cutefish-disk-utility": ("gnome-disks",),
        "preferences-system": ("preferences-system",),
        "utilities-terminal": ("utilities-terminal", "terminal"),
        "cutefish-terminal": ("utilities-terminal", "terminal"),
        "cutefish-calculator": ("calc",),
        "cutefish-calendar": ("calendar",),
        "cutefish-filemanager": ("file-manager",),
        "cutefish-settings": ("preferences-system",),
        "cutefish-screenshot": ("accessories-screenshot",),
        "com.microsoft.VSCode": ("vscode",),
    }
    names = (name, *aliases.get(name, ()))
    themes = ["Cutefish", "hicolor", "breeze"]
    bases = icon_data_dirs()

    # Cutefish theme lookups take precedence globally over inherited themes.
    for theme in themes:
        for base in bases:
            theme_root = base / theme
            if theme_root.is_dir():
                for candidate_name in names:
                    match = find_theme_icon(theme_root, candidate_name, suffixes)
                    if match is not None:
                        return match

    pixmap_dirs = [
        expand("~/.local/share/pixmaps"),
        Path("/usr/local/share/pixmaps"),
        Path("/usr/share/pixmaps"),
    ]
    for base in pixmap_dirs:
        for candidate_name in names:
            for suffix in suffixes:
                match = base / (candidate_name + suffix)
                if match.is_file():
                    return match.resolve()
    return None


def patch_user_desktop_entries(
    desktop_icon_overrides: dict[str, str],
    data_home: Path | None = None,
    backup_dir: Path | None = None,
) -> int:
    for filename, icon_name in desktop_icon_overrides.items():
        if Path(filename).name != filename or not re.fullmatch(
            r"[A-Za-z0-9._-]+", icon_name
        ):
            raise ValueError(
                f"Invalid desktop icon override: {filename!r} -> {icon_name!r}"
            )

    data_home = (
        Path(data_home).resolve()
        if data_home is not None
        else expand(os.environ.get("XDG_DATA_HOME", "~/.local/share"))
    )
    applications_dir = data_home / "applications"
    backup_dir = backup_dir or expand("~/.local/share/cutefish-icons-mask/desktop-backups")
    if not applications_dir.is_dir():
        applications_dir.mkdir(parents=True, exist_ok=True)

    changed = 0
    desktop_sources = [
        (desktop_dir, path)
        for desktop_dir in desktop_dirs()
        for path in sorted(desktop_dir.rglob("*.desktop"))
    ]
    for desktop_dir, path in desktop_sources:
        relative = path.relative_to(desktop_dir)
        is_user_entry = desktop_dir == applications_dir
        target = applications_dir / relative
        if not is_user_entry and target.exists():
            continue

        configured_icon = desktop_icon_overrides.get(path.name) if is_user_entry else None
        contents = path.read_text(encoding="utf-8")
        entry = re.search(
            r"(?ms)^\[Desktop Entry\]\s*\n(.*?)(?=^\[|\Z)",
            contents,
        )
        if entry is None:
            if is_user_entry and configured_icon is not None:
                raise ValueError(f"No [Desktop Entry] section found in {path}")
            continue
        section = entry.group(1)
        entry_type = re.search(r"(?m)^Type=(.*)$", section)
        if entry_type is not None and entry_type.group(1).strip() != "Application":
            continue
        if any(
            re.search(rf"(?m)^{key}=(true|1|yes)\s*$", section, re.IGNORECASE)
            for key in ("NoDisplay", "Hidden")
        ):
            continue
        icon = re.search(r"(?m)^Icon=(.*)$", section)
        if icon is None:
            if is_user_entry and configured_icon is not None:
                raise ValueError(f"No Icon entry found in [Desktop Entry] of {path}")
            continue

        current_icon = icon.group(1).strip()
        if configured_icon is not None:
            target_icon = configured_icon
        elif Path(current_icon).is_absolute() and Path(current_icon).is_file():
            target_icon = path.stem
        else:
            continue
        if current_icon == target_icon:
            continue

        backup = backup_dir / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            shutil.copy2(path, backup)
        updated_entry = re.sub(
            r"(?m)^Icon=.*$",
            f"Icon={target_icon}",
            section,
            count=1,
        )
        updated = contents[: entry.start(1)] + updated_entry + contents[entry.end(1) :]
        if not is_user_entry:
            target.parent.mkdir(parents=True, exist_ok=True)
            marker = backup.with_name(backup.name + ".generated")
            marker.write_text(
                hashlib.sha256(updated.encode("utf-8")).hexdigest(),
                encoding="ascii",
            )
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=target.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        changed += 1

    if changed and shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(applications_dir)], check=True)
    if changed:
        LOG.info("Updated %d user-local desktop icon references", changed)
    return changed


def load_svg(path: Path, resolution: int) -> Image.Image:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            ["rsvg-convert", "-w", str(resolution), "-h", str(resolution), "-o", str(tmp_path), str(path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        with Image.open(tmp_path) as image:
            return image.convert("RGBA")
    finally:
        tmp_path.unlink(missing_ok=True)


def load_image(path: Path, resolution: int) -> Image.Image:
    if path.suffix.lower() == ".svg":
        return load_svg(path, resolution)
    if path.suffix.lower() == ".xpm":
        with Image.open(path) as image:
            return image.convert("RGBA")
    with Image.open(path) as image:
        image.load()
        return image.convert("RGBA")


def alpha_bbox(image: Image.Image) -> tuple[int, int, int, int]:
    alpha = image.getchannel("A")
    bbox = alpha.getbbox()
    return bbox or (0, 0, image.width, image.height)


def opaque_bbox(image: Image.Image) -> tuple[int, int, int, int]:
    alpha = image.getchannel("A")
    opaque = alpha.point(lambda value: 255 if value >= 128 else 0)
    return opaque.getbbox() or alpha_bbox(image)


def edge_pixels(image: Image.Image) -> tuple[list[tuple[int, int, int]], list[list[float]]]:
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    width, height = rgba.size
    depth = max(1, int(min(width, height) * 0.35))
    colors: list[tuple[int, int, int]] = []
    distances: list[list[float]] = []
    sides = ("top", "right", "bottom", "left")

    for side in sides:
        horizontal = side in ("top", "bottom")
        span = width if horizontal else height
        side_distances: list[float] = []
        for index in range(24):
            position = round((0.18 + 0.64 * index / 23) * (span - 1))
            for distance in range(depth):
                x, y = {
                    "top": (position, distance),
                    "right": (width - 1 - distance, position),
                    "bottom": (position, height - 1 - distance),
                    "left": (distance, position),
                }[side]
                if alpha.getpixel((x, y)) >= 220:
                    colors.append(rgba.getpixel((x, y))[:3])
                    side_distances.append(distance / min(width, height))
                    break
        distances.append(side_distances)
    return colors, distances


def has_full_surface(
    image: Image.Image,
    distances: list[list[float]] | None = None,
) -> bool:
    if distances is None:
        _, distances = edge_pixels(image)
    if len(distances) != 4 or any(len(side) < 18 for side in distances):
        return False
    # A full app tile reaches close to all four sides; standalone marks do not.
    return all(sum(side) / len(side) <= 0.11 for side in distances)


def is_near_full_circle(
    image: Image.Image,
    distances: list[list[float]] | None = None,
) -> bool:
    left, top, right, bottom = alpha_bbox(image)
    width = right - left
    height = bottom - top
    if min(width / image.width, height / image.height) < 0.78:
        return False
    if abs(width - height) / max(width, height) > 0.12:
        return False
    if (
        abs((left + right) / 2 - image.width / 2) / image.width > 0.08
        or abs((top + bottom) / 2 - image.height / 2) / image.height > 0.08
    ):
        return False

    if distances is None:
        _, distances = edge_pixels(image)
    if len(distances) != 4 or any(len(side) < 22 for side in distances):
        return False
    spreads = [max(side) - min(side) for side in distances]
    means = [sum(side) / len(side) for side in distances]
    return (
        all(spread >= 0.05 for spread in spreads)
        and all(mean <= 0.16 for mean in means)
        and max(means) - min(means) <= 0.06
    )


def sampled_icon_colors(
    image: Image.Image,
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    from collections import defaultdict

    rgba = image.convert("RGBA")
    rgba.thumbnail((96, 96), Image.Resampling.LANCZOS)
    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = defaultdict(list)
    for pixel in rgba.getdata():
        if pixel[3] >= 200:
            color = pixel[:3]
            buckets[tuple(channel // 16 for channel in color)].append(color)
    if not buckets:
        return ((255, 255, 255), (255, 255, 255))

    bucket_colors: list[tuple[int, tuple[int, int, int]]] = []
    for matching in buckets.values():
        representative = tuple(
            sorted(color[index] for color in matching)[len(matching) // 2]
            for index in range(3)
        )
        bucket_colors.append((len(matching), representative))
    bucket_colors.sort(key=lambda item: (-item[0], item[1]))

    chromatic = [
        color for _, color in bucket_colors
        if colorsys.rgb_to_hsv(*(channel / 255 for channel in color))[1] >= 0.2
    ]
    candidates = chromatic or [color for _, color in bucket_colors]
    first = candidates[0]
    second = next(
        (
            color for color in candidates[1:]
            if sum((a - b) ** 2 for a, b in zip(first, color)) >= 40**2
        ),
        first,
    )
    return first, second


def darken_color(color: tuple[int, int, int], factor: float = 0.52) -> tuple[int, int, int]:
    return tuple(round(channel * factor) for channel in color)


def is_whitish_color(color: tuple[int, int, int]) -> bool:
    hue, saturation, value = colorsys.rgb_to_hsv(
        *(channel / 255 for channel in color)
    )
    return saturation <= 0.3 and value >= 0.9


def gradient_color(color: tuple[int, int, int]) -> tuple[int, int, int]:
    return GRADIENT_FALLBACK_COLOR if is_whitish_color(color) else color


def sampled_gradient_stops(
    image: Image.Image,
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    top, bottom = (
        gradient_color(color) for color in sampled_icon_colors(image)
    )
    distance_squared = sum((a - b) ** 2 for a, b in zip(top, bottom))
    if distance_squared < NEAR_COLOR_DISTANCE**2:
        bottom = GRADIENT_FALLBACK_COLOR
    return darken_color(top), darken_color(bottom)


def background_color(treatment: str) -> tuple[int, int, int, int]:
    value = treatment.strip().lower()
    if value == "white":
        return (255, 255, 255, 255)
    if value == "transparent":
        return (0, 0, 0, 0)
    if len(value) == 7 and value.startswith("#"):
        try:
            return (int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16), 255)
        except ValueError as exc:
            raise ValueError(f"Invalid background color: {treatment}") from exc
    raise ValueError(f"Unsupported background treatment: {treatment}")


def background_layer(image: Image.Image, size: int, treatment: str) -> Image.Image:
    if treatment.strip().lower() != "sampled":
        return Image.new("RGBA", (size, size), background_color(treatment))

    top_color, bottom_color = sampled_gradient_stops(image)
    gradient = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(gradient)
    for y in range(size):
        blend = y / max(1, size - 1)
        color = tuple(
            round(top * (1 - blend) + bottom * blend)
            for top, bottom in zip(top_color, bottom_color)
        )
        draw.line((0, y, size - 1, y), fill=(*color, 255))
    return gradient


def alpha_centroid(image: Image.Image) -> tuple[float, float]:
    alpha = image.getchannel("A").resize((32, 32), Image.Resampling.BOX)
    weights = list(alpha.getdata())
    total = sum(weights)
    if total == 0:
        return (0.5, 0.5)
    x_center = sum((index % 32 + 0.5) * weight for index, weight in enumerate(weights)) / (32 * total)
    y_center = sum((index // 32 + 0.5) * weight for index, weight in enumerate(weights)) / (32 * total)
    return (x_center, y_center)


@functools.lru_cache(maxsize=32)
def superellipse_mask(size: int, exponent: float, scale: int = 8) -> Image.Image:
    high = size * scale
    mask = Image.new("L", (high, high), 0)
    n = max(2.0, exponent)
    points = []
    for step in range(4096):
        angle = 2 * 3.141592653589793 * step / 4096
        cosine = math.cos(angle)
        sine = math.sin(angle)
        x = high / 2 + high / 2 * (1 if cosine >= 0 else -1) * abs(cosine) ** (2 / n)
        y = high / 2 + high / 2 * (1 if sine >= 0 else -1) * abs(sine) ** (2 / n)
        points.append((x, y))
    ImageDraw.Draw(mask).polygon(points, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def normalize_layers(
    image: Image.Image, size: int, config: Config
) -> tuple[Image.Image, Image.Image, Image.Image, int]:
    _, edge_distances = edge_pixels(image)
    full_surface = has_full_surface(image, edge_distances)
    near_full_circle = is_near_full_circle(image, edge_distances)
    artwork = image.crop(opaque_bbox(image) if full_surface else alpha_bbox(image))

    inset = max(0, int(round(size * config.tile_inset)))
    tile_size = max(1, size - 2 * inset)
    padding = int(round(tile_size * config.internal_padding))
    if near_full_circle:
        scale_factor = config.full_bleed_scale * math.sqrt(2)
    else:
        scale_factor = config.full_bleed_scale if full_surface else config.glyph_scale
    available = max(1, int(round((tile_size - 2 * padding) * scale_factor)))
    scale = min(available / artwork.width, available / artwork.height)
    new_width = max(1, int(round(artwork.width * scale)))
    new_height = max(1, int(round(artwork.height * scale)))
    artwork = artwork.resize((new_width, new_height), Image.Resampling.LANCZOS)

    tile = background_layer(image, tile_size, config.background)
    if full_surface or near_full_circle:
        left = (tile_size - new_width) // 2
        top = (tile_size - new_height) // 2
    else:
        center_x, center_y = alpha_centroid(artwork)
        left = round(tile_size / 2 - new_width * center_x)
        top = round(tile_size / 2 - new_height * center_y)
    tile.alpha_composite(artwork, (left, top))

    supersampling = min(config.mask_supersampling, max(1, 8192 // tile_size))
    mask = superellipse_mask(tile_size, config.superellipse_exponent, supersampling)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow_mask = Image.new("L", (size, size), 0)
    shadow_offset = round(size * config.shadow_offset_y)
    shadow_mask.paste(mask, (inset, inset + shadow_offset))
    shadow_mask = shadow_mask.filter(
        ImageFilter.GaussianBlur(max(0.5, size * config.shadow_blur))
    )
    shadow_mask = shadow_mask.point(
        lambda value: round(value * config.shadow_opacity)
    )
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow.putalpha(shadow_mask)
    return tile, shadow, mask, inset


def compose_icon_layers(
    tile: Image.Image, shadow: Image.Image, mask: Image.Image, inset: int
) -> Image.Image:
    size = shadow.width
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    tile = tile.copy()
    tile.putalpha(ImageChops_multiply(tile.getchannel("A"), mask))
    canvas.alpha_composite(shadow)
    canvas.alpha_composite(tile, (inset, inset))
    return canvas


def normalize_image(image: Image.Image, size: int, config: Config) -> Image.Image:
    tile, shadow, mask, inset = normalize_layers(image, size, config)
    return compose_icon_layers(tile, shadow, mask, inset)


def normalize_icon(source: Path, size: int, config: Config) -> Image.Image:
    image = load_image(source, config.output_resolution)
    return normalize_image(image, size, config)


def superellipse_svg_path(
    size: float,
    inset: float,
    exponent: float,
    origin_x: float = 0,
    origin_y: float = 0,
) -> str:
    tile_size = size - 2 * inset
    radius = tile_size / 2
    center_x = origin_x + inset + radius
    center_y = origin_y + inset + radius
    power = 2 / max(2.0, exponent)
    points = []
    for step in range(2048):
        angle = 2 * math.pi * step / 2048
        cosine = math.cos(angle)
        sine = math.sin(angle)
        x = center_x + radius * (1 if cosine >= 0 else -1) * abs(cosine) ** power
        y = center_y + radius * (1 if sine >= 0 else -1) * abs(sine) ** power
        points.append(f"{x:.3f},{y:.3f}")
    return "M" + " L".join(points) + " Z"


def png_data_uri(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def scalable_svg(
    tile: Image.Image,
    shadow: Image.Image,
    inset: int,
    config: Config,
) -> str:
    size = shadow.width
    tile_size = tile.width
    path = superellipse_svg_path(size, inset, config.superellipse_exponent)
    shadow_uri = png_data_uri(shadow)
    tile_uri = png_data_uri(tile)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink" width="{size}" '
        f'height="{size}" viewBox="0 0 {size} {size}">'
        f'<defs><clipPath id="tile" clipPathUnits="userSpaceOnUse">'
        f'<path d="{path}"/></clipPath></defs>'
        f'<image x="0" y="0" width="{size}" height="{size}" '
        f'xlink:href="{shadow_uri}"/>'
        f'<image x="{inset}" y="{inset}" width="{tile_size}" '
        f'height="{tile_size}" clip-path="url(#tile)" '
        f'xlink:href="{tile_uri}"/>'
        "</svg>"
    )


def ImageChops_multiply(a: Image.Image, b: Image.Image) -> Image.Image:
    from PIL import ImageChops
    return ImageChops.multiply(a, b)


def write_theme(config: Config, icons: dict[str, Path], force: bool = False) -> dict[str, object]:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output_dir / "generation.json"
    previous: dict[str, object] = {}
    if manifest_path.is_file():
        try:
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    config_signature = hashlib.sha256(
        json.dumps({
            "rendering_version": RENDERING_VERSION,
            "resolution": config.output_resolution,
            "exponent": config.superellipse_exponent,
            "mask_supersampling": config.mask_supersampling,
            "padding": config.internal_padding,
            "full_bleed_scale": config.full_bleed_scale,
            "glyph_scale": config.glyph_scale,
            "tile_inset": config.tile_inset,
            "shadow_opacity": config.shadow_opacity,
            "shadow_blur": config.shadow_blur,
            "shadow_offset_y": config.shadow_offset_y,
            "background": config.background,
            "quality": config.png_quality,
            "launchpad_size": config.launchpad_size,
        }, sort_keys=True).encode()
    ).hexdigest()

    generated: list[str] = []
    skipped: list[str] = []
    failures: list[str] = []
    dated_icons: set[str] = set()
    raw_entries = previous.get("icons", {}) if isinstance(previous, dict) else {}
    old_entries = raw_entries if isinstance(raw_entries, dict) else {}
    fixed_sizes = tuple(sorted(set(config.fixed_sizes + (config.launchpad_size,))))
    active_names = {
        "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
        for name, _ in icons.items()
    }

    for stale_key in set(old_entries) - set(icons):
        stale_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in stale_key)
        if stale_name not in active_names:
            for directory in ("scalable", *(str(size) for size in fixed_sizes)):
                (config.output_dir / "apps" / directory / f"{stale_name}.png").unlink(missing_ok=True)
            (config.output_dir / "apps" / "scalable" / f"{stale_name}.svg").unlink(missing_ok=True)
        old_entries.pop(stale_key, None)

    for name, source in sorted(set(icons.items())):
        try:
            safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
            dated_source = dated_icon_for_source(source)
            if dated_source is not None:
                dated_names = {safe_name, dated_source.stem}
                dated_dir = config.output_dir / "apps" / "scalable@dated"
                dated_dir.mkdir(parents=True, exist_ok=True)
                contents = dated_icon_content(
                    dated_source,
                    config.tile_inset,
                    config.superellipse_exponent,
                )
                for dated_name in dated_names:
                    dated_path = dated_dir / f"{dated_name}.svg"
                    if not dated_path.is_file() or dated_path.read_bytes() != contents:
                        dated_path.write_bytes(contents)
                    dated_icons.add(dated_name)
                for size in fixed_sizes:
                    (config.output_dir / "apps" / str(size) / f"{safe_name}.png").unlink(
                        missing_ok=True
                    )

            source_hash = file_hash(source)
            key = name
            old = old_entries.get(key, {})
            if not force and old.get("source_hash") == source_hash and old.get("config_signature") == config_signature:
                old["source"] = str(source)
                old_entries[key] = old
                skipped.append(key)
                continue

            apps_dir = config.output_dir / "apps" / "scalable"
            apps_dir.mkdir(parents=True, exist_ok=True)

            source_image = load_image(source, config.output_resolution)
            tile, shadow, _, inset = normalize_layers(
                source_image, config.output_resolution, config
            )
            (apps_dir / f"{safe_name}.png").unlink(missing_ok=True)
            (apps_dir / f"{safe_name}.svg").write_text(
                scalable_svg(tile, shadow, inset, config), encoding="utf-8"
            )
            for size in fixed_sizes:
                fixed_dir = config.output_dir / "apps" / str(size)
                fixed_dir.mkdir(parents=True, exist_ok=True)
                if dated_source is not None:
                    continue
                normalized = normalize_image(source_image, size, config)
                normalized.save(fixed_dir / f"{safe_name}.png", "PNG", optimize=True)

            generated.append(key)
            old_entries[key] = {
                "source": str(source),
                "source_hash": source_hash,
                "config_signature": config_signature,
            }
        except Exception as exc:
            LOG.error("Failed to normalize %s from %s: %s", name, source, exc)
            failures.append(name)

    previous_dated_icons = previous.get("dated_icons", []) if isinstance(previous, dict) else []
    if isinstance(previous_dated_icons, list):
        for stale_name in set(previous_dated_icons) - dated_icons:
            stale_path = config.output_dir / "apps" / "scalable@dated" / f"{stale_name}.svg"
            stale_path.unlink(missing_ok=True)

    fixed_dirs = ",".join(f"apps/{size}" for size in fixed_sizes) + ",apps/scalable"
    lines = [
        "[Icon Theme]",
        f"Name={config.theme_name}",
        "Comment=Unified application icon theme generated by cutefish-normalize-icons",
        f"Inherits={config.base_theme},hicolor,breeze",
        "DisplayDepth=32",
        f"Directories={fixed_dirs}",
        "",
        "[apps/scalable]",
        "Size=512",
        "Context=Applications",
        "MinSize=16",
        "MaxSize=512",
        "Type=Scalable",
        "",
    ]
    for size in fixed_sizes:
        lines.extend([
            f"[apps/{size}]",
            f"Size={size}",
            "Context=Applications",
            "Type=Fixed",
            "",
        ])
    (config.output_dir / "index.theme").write_text("\n".join(lines), encoding="utf-8")

    manifest = {
        "theme_name": config.theme_name,
        "config_signature": config_signature,
        "icons": old_entries,
        "dated_icons": sorted(dated_icons),
        "generated": generated,
        "skipped": skipped,
        "failures": failures,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def create_preview(config: Config, icons: dict[str, Path]) -> Path:
    config.preview_dir.mkdir(parents=True, exist_ok=True)
    items = list(sorted(set(icons.items())))[:config.preview_limit]
    if not items:
        return config.preview_dir / "comparison.png"

    cell_width, cell_height = 440, 300
    columns = 4
    rows = (len(items) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * cell_width, rows * (cell_height + 32)), "white")
    draw = ImageDraw.Draw(sheet)

    for index, (name, source) in enumerate(items):
        col = index % columns
        row = index // columns
        x0 = col * cell_width
        y0 = row * (cell_height + 32)
        try:
            original = load_image(source, 512)
            bbox = alpha_bbox(original)
            original = original.crop(bbox)
            original.thumbnail((220, 220), Image.Resampling.LANCZOS)
            normalized = normalize_icon(source, 256, config)

            ox = x0 + 10 + (220 - original.width) // 2
            oy = y0 + 8 + (220 - original.height) // 2
            sheet.paste(original, (ox, oy), original)

            nx = x0 + 10 + 220 + (220 - normalized.width) // 2
            ny = y0 + 8 + (220 - normalized.height) // 2
            sheet.paste(normalized, (nx, ny), normalized)
            label = name[:26]
            draw.text((x0 + 12, y0 + 230), label, fill="black")
            draw.text((x0 + 10, y0 + 250), "Original", fill="black")
            draw.text((x0 + 125, y0 + 250), "Normalized", fill="black")
        except Exception as exc:
            LOG.warning("Preview failed for %s: %s", name, exc)

    output = config.preview_dir / "comparison.png"
    sheet.save(output, "PNG", optimize=True)
    return output


def validate_theme(config: Config) -> int:
    errors: list[str] = []
    scalable = config.output_dir / "apps" / "scalable"
    if not scalable.is_dir():
        errors.append("Missing scalable application icon directory")
    for size in config.fixed_sizes:
        if not (config.output_dir / "apps" / str(size)).is_dir():
            errors.append(f"Missing apps/{size} directory")
    if not (config.output_dir / "index.theme").is_file():
        errors.append("Missing index.theme")
    scalable_svgs = {path.stem for path in scalable.glob("*.svg")}
    if not scalable_svgs:
        errors.append("Missing scalable application SVG icons")
    svg_namespace = "{http://www.w3.org/2000/svg}"
    for path in scalable.glob("*.svg"):
        try:
            root = ElementTree.parse(path).getroot()
            if root.tag != f"{svg_namespace}svg" or root.find(f".//{svg_namespace}clipPath") is None:
                errors.append(f"Missing vector squircle clip: {path}")
        except (ElementTree.ParseError, OSError) as exc:
            errors.append(f"Invalid scalable SVG {path}: {exc}")
    for path in scalable.glob("*.png"):
        errors.append(f"Unexpected raster icon in scalable directory: {path}")
    if errors:
        for error in errors:
            LOG.error("%s", error)
        return 1
    LOG.info("Theme validation passed: %s", config.output_dir)
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a normalized Cutefish application icon theme")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--preview", action="store_true", help="Generate a before-and-after preview only")
    parser.add_argument("--force", action="store_true", help="Regenerate unchanged icons")
    parser.add_argument("--validate", action="store_true", help="Validate the generated theme")
    parser.add_argument(
        "--patch-desktop-entries",
        action="store_true",
        help="Apply configured and absolute-path icon overrides to user desktop entries",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    config = Config.load(args.config)
    if args.patch_desktop_entries:
        patch_user_desktop_entries(config.desktop_icon_overrides)
        return 0

    icons = discover_desktop_icons(
        config.custom_icons,
        config.desktop_icon_overrides,
    )
    LOG.info("Discovered %d application icon entries", len(icons))

    if args.preview:
        output = create_preview(config, icons)
        LOG.info("Preview written to %s", output)
        return 0

    manifest = write_theme(config, icons, force=args.force)
    LOG.info(
        "Generated %d icons, skipped %d, failed %d",
        len(manifest["generated"]),
        len(manifest["skipped"]),
        len(manifest["failures"]),
    )
    if args.validate:
        return validate_theme(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
