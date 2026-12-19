#!/usr/bin/env python3

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import pwd
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

import icon_normalizer


LOG = logging.getLogger("cutefish-app-icon-patcher")
CUTEEFISH_ICNS_SCALE = (56.0 / 64) / (824.0 / 1024)
ICON_SIZES = (
    (16, b"icp4"),
    (32, b"icp5"),
    (64, b"icp6"),
    (128, b"ic07"),
    (256, b"ic08"),
    (512, b"ic09"),
    (1024, b"ic10"),
)
APPLICATIONS_DIR = Path("/Applications")


@dataclass(frozen=True)
class PatchPlan:
    target: Path
    backup: Path
    original: bytes
    original_hash: str
    patched: bytes
    patched_hash: str
    mode: int


def digest(contents: bytes) -> str:
    return hashlib.sha256(contents).hexdigest()


def default_backup_dir() -> Path:
    return Path.home() / ".local/share/cutefish-icons-mask/app-icons"


def validate_backup_location(backup_dir: Path, user_home: Path) -> None:
    if os.geteuid() == 0 and os.environ.get("SUDO_UID"):
        sudo_user_home = Path(
            pwd.getpwuid(int(os.environ["SUDO_UID"])).pw_dir
        )
        if os.path.abspath(user_home) != os.path.abspath(sudo_user_home):
            raise ValueError("Backup home does not match the invoking sudo user")

    home = Path(os.path.abspath(user_home))
    backup_dir = Path(os.path.abspath(backup_dir))
    if not backup_dir.is_relative_to(home) or backup_dir == home:
        raise ValueError(f"App icon backups must stay under the user's home: {backup_dir}")
    current = home
    for part in backup_dir.relative_to(home).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing symbolic-link backup path component: {current}")


def image_to_icns(image: Image.Image, config: icon_normalizer.Config) -> bytes:
    chunks: list[bytes] = []
    for size, chunk_type in ICON_SIZES:
        normalized = icon_normalizer.normalize_image(image, size, config)
        # Cutefish enlarges ICNS art before clipping it to the app tile.
        center = (size - 1) / 2
        scale = CUTEEFISH_ICNS_SCALE
        normalized = normalized.transform(
            (size, size),
            Image.Transform.AFFINE,
            (
                scale,
                0,
                center * (1 - scale),
                0,
                scale,
                center * (1 - scale),
            ),
            Image.Resampling.BICUBIC,
            fillcolor=(0, 0, 0, 0),
        )
        buffer = io.BytesIO()
        normalized.save(buffer, format="PNG", optimize=True)
        png = buffer.getvalue()
        chunks.append(chunk_type + (len(png) + 8).to_bytes(4, "big") + png)
    contents = b"".join(chunks)
    return b"icns" + (len(contents) + 8).to_bytes(4, "big") + contents


def read_manifest(backup_dir: Path) -> dict[str, dict[str, str]]:
    if backup_dir.is_symlink():
        raise ValueError(f"Refusing symbolic-link backup directory: {backup_dir}")
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.exists():
        return {}
    if manifest_path.is_symlink():
        raise ValueError(f"Refusing symbolic-link backup manifest: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read app icon backup manifest: {exc}") from exc
    records = manifest.get("icons") if isinstance(manifest, dict) else None
    if not isinstance(records, dict):
        raise ValueError(f"Invalid app icon backup manifest: {manifest_path}")
    return {
        target: record
        for target, record in records.items()
        if isinstance(target, str) and isinstance(record, dict)
    }


def validated_bundle_target(target: Path, applications_dir: Path) -> Path:
    target = Path(os.path.abspath(target))
    applications_dir = Path(os.path.abspath(applications_dir))
    if (
        target.suffix.lower() != ".icns"
        or target.parent.name != "Resources"
        or target.parent.parent.name != "Contents"
        or target.parent.parent.parent.parent != applications_dir
        or not target.parent.parent.parent.name.endswith(".app")
    ):
        raise ValueError(f"Icon is not in a top-level app bundle: {target}")
    if any(
        part.is_symlink()
        for part in (
            target,
            target.parent,
            target.parent.parent,
            target.parent.parent.parent,
        )
    ):
        raise ValueError(f"Refusing symbolic-link app icon path: {target}")
    return target


def backup_path_for(target: Path, backup_dir: Path) -> Path:
    name = hashlib.sha256(str(target).encode("utf-8")).hexdigest() + ".icns"
    return backup_dir / name


def write_atomic(
    target: Path,
    contents: bytes,
    mode: int,
    owner: tuple[int, int] | None = None,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if owner is not None and os.geteuid() == 0:
            os.chown(temporary, owner[0], owner[1])
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def invoking_user_owner() -> tuple[int, int]:
    try:
        return int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
    except (KeyError, ValueError):
        return os.getuid(), os.getgid()


def make_plan(
    applications_dir: Path,
    backup_dir: Path,
    config: icon_normalizer.Config,
) -> tuple[list[PatchPlan], dict[str, dict[str, str]]]:
    records = read_manifest(backup_dir)
    plans: list[PatchPlan] = []
    updated_records = dict(records)
    for _, discovered_path in sorted(
        icon_normalizer.discover_macos_app_icons(applications_dir).items()
    ):
        if discovered_path.suffix.lower() != ".icns":
            LOG.warning("Skipping non-ICNS macOS app icon: %s", discovered_path)
            continue
        target = validated_bundle_target(discovered_path, applications_dir)
        current = target.read_bytes()
        current_hash = digest(current)
        previous = records.get(str(target))
        backup = backup_path_for(target, backup_dir)

        if previous is not None:
            recorded_backup = Path(previous.get("backup", ""))
            if recorded_backup != backup or recorded_backup.is_symlink():
                raise ValueError(f"Invalid backup path recorded for {target}")
            backup = recorded_backup
            previous_backup_hash = previous.get("original_hash")
            previous_patched_hash = previous.get("patched_hash")
            if current_hash == previous_patched_hash:
                if not backup.is_file() or digest(backup.read_bytes()) != previous_backup_hash:
                    raise ValueError(f"Original icon backup is missing or damaged: {backup}")
                original = backup.read_bytes()
            else:
                original = current
        else:
            original = current

        original_hash = digest(original)
        with Image.open(io.BytesIO(original)) as source_image:
            source_image.load()
            patched = image_to_icns(source_image.convert("RGBA"), config)
        patched_hash = digest(patched)
        plans.append(
            PatchPlan(
                target=target,
                backup=backup,
                original=original,
                original_hash=original_hash,
                patched=patched,
                patched_hash=patched_hash,
                mode=stat.S_IMODE(target.stat().st_mode),
            )
        )
        updated_records[str(target)] = {
            "backup": str(backup),
            "original_hash": original_hash,
            "patched_hash": patched_hash,
        }
    return plans, updated_records


def needs_root(
    applications_dir: Path,
    backup_dir: Path,
    config: icon_normalizer.Config,
    restoring: bool,
) -> bool:
    if os.geteuid() == 0:
        return False
    if restoring:
        for target_string, record in read_manifest(backup_dir).items():
            target = Path(target_string)
            if target.is_file() and not target.is_symlink():
                if digest(target.read_bytes()) == record.get("patched_hash") and not os.access(
                    target.parent, os.W_OK
                ):
                    return True
        return False

    plans, _ = make_plan(applications_dir, backup_dir, config)
    for plan in plans:
        if digest(plan.target.read_bytes()) != plan.patched_hash and not os.access(
            plan.target.parent, os.W_OK
        ):
            return True
        if (
            not plan.backup.is_file()
            or digest(plan.backup.read_bytes()) != plan.original_hash
        ):
            parent = plan.backup.parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            if not os.access(parent, os.W_OK):
                return True
    return False


def apply_patches(
    applications_dir: Path,
    backup_dir: Path,
    config: icon_normalizer.Config,
) -> None:
    plans, records = make_plan(applications_dir, backup_dir, config)
    if not plans:
        LOG.info("No macOS app ICNS files found to normalize")
        return

    backup_dir.mkdir(parents=True, exist_ok=True)
    owner = invoking_user_owner()
    for plan in plans:
        if (
            not plan.backup.is_file()
            or digest(plan.backup.read_bytes()) != plan.original_hash
        ):
            write_atomic(plan.backup, plan.original, 0o644, owner)
    manifest_path = backup_dir / "manifest.json"
    manifest_bytes = json.dumps(
        {"icons": records}, indent=2, sort_keys=True
    ).encode("utf-8")
    write_atomic(manifest_path, manifest_bytes, 0o644, owner)

    changed = 0
    for plan in plans:
        if digest(plan.target.read_bytes()) == plan.patched_hash:
            continue
        target_stat = plan.target.stat()
        write_atomic(
            plan.target,
            plan.patched,
            plan.mode,
            (target_stat.st_uid, target_stat.st_gid),
        )
        changed += 1
    LOG.info(
        "Normalized %d macOS app icons (%d changed)",
        len(plans),
        changed,
    )
    LOG.info(
        "Log out and back in to refresh app icons already cached by the Cutefish session"
    )


def restore_patches(applications_dir: Path, backup_dir: Path) -> None:
    records = read_manifest(backup_dir)
    restored = 0
    for target_string, record in records.items():
        target = validated_bundle_target(Path(target_string), applications_dir)
        backup = backup_path_for(target, backup_dir)
        if record.get("backup") != str(backup) or backup.is_symlink():
            raise ValueError(f"Invalid backup path recorded for {target}")
        if not backup.is_file():
            LOG.warning("Missing original icon backup: %s", backup)
            continue

        original = backup.read_bytes()
        if digest(original) != record.get("original_hash"):
            raise ValueError(f"Original icon backup failed its checksum: {backup}")
        if not target.is_file():
            LOG.info("App icon no longer exists; leaving its bundle unchanged: %s", target)
        elif target.is_symlink():
            LOG.warning("Refusing to restore through symbolic link: %s", target)
            continue
        elif digest(target.read_bytes()) == record.get("patched_hash"):
            target_stat = target.stat()
            write_atomic(
                target,
                original,
                stat.S_IMODE(target_stat.st_mode),
                (target_stat.st_uid, target_stat.st_gid),
            )
            restored += 1
        else:
            LOG.warning("App icon changed since normalization; preserving it: %s", target)
        backup.unlink()

    manifest_path = backup_dir / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        manifest_path.unlink()
    try:
        backup_dir.rmdir()
    except OSError:
        pass
    LOG.info("Restored original macOS app icons")
    if restored:
        LOG.info(
            "Log out and back in to refresh app icons already cached by the Cutefish session"
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Normalize and restore macOS app bundle ICNS files"
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--apply", action="store_true")
    action.add_argument("--restore", action="store_true")
    action.add_argument("--needs-root", action="store_true")
    action.add_argument("--needs-root-to-restore", action="store_true")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--applications-dir", type=Path, default=APPLICATIONS_DIR)
    parser.add_argument("--backup-dir", type=Path, default=default_backup_dir())
    parser.add_argument("--user-home", type=Path, default=Path.home())
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    validate_backup_location(args.backup_dir, args.user_home)
    config = icon_normalizer.Config.load(args.config)
    if args.needs_root or args.needs_root_to_restore:
        return int(
            not needs_root(
                args.applications_dir,
                args.backup_dir,
                config,
                restoring=args.needs_root_to_restore,
            )
        )
    if args.apply:
        apply_patches(args.applications_dir, args.backup_dir, config)
    elif args.restore:
        restore_patches(args.applications_dir, args.backup_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
