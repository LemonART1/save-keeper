# -*- coding: utf-8 -*-
"""Zip копии сохранений с манифестом, проверка и восстановление."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .paths import is_link_or_junction, safe_target_path, validate_relative_path

MANIFEST_NAME = ".savekeeper/manifest.json"


@dataclass(frozen=True)
class FileEntry:
    path: str
    size: int
    mtime_ns: int
    sha256: str


def utc_now_iso(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_tree(root: Path, progress=None) -> tuple[dict[str, FileEntry], list[dict]]:
    root_path = Path(root).resolve()
    entries: dict[str, FileEntry] = {}
    skipped: list[dict] = []
    seen = 0
    for current, dirnames, filenames in os.walk(root_path, topdown=True, followlinks=False):
        current_path = Path(current)
        safe_dirs = []
        for dirname in dirnames:
            child = current_path / dirname
            if is_link_or_junction(child):
                skipped.append({"path": child.relative_to(root_path).as_posix(), "reason": "link"})
            else:
                safe_dirs.append(dirname)
        dirnames[:] = safe_dirs
        for filename in filenames:
            path = current_path / filename
            rel = path.relative_to(root_path).as_posix()
            seen += 1
            if progress:
                progress(seen, rel)
            if is_link_or_junction(path):
                skipped.append({"path": rel, "reason": "link"})
                continue
            if not path.is_file():
                skipped.append({"path": rel, "reason": "not_file"})
                continue
            try:
                stat = path.stat()
                digest = hash_file(path)
            except (PermissionError, FileNotFoundError, OSError):
                skipped.append({"path": rel, "reason": "locked"})
                continue
            entries[rel] = FileEntry(rel, stat.st_size, stat.st_mtime_ns, digest)
    return entries, skipped


def atomic_write_json(dest: Path, payload: dict) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, dest)


def game_store_dir(store_dir: Path, game_id: str) -> Path:
    return Path(store_dir) / str(game_id)


def backup_zip_path(store_dir: Path, game_id: str, backup_id: str) -> Path:
    return game_store_dir(store_dir, game_id) / f"{backup_id}.zip"


def backup_meta_path(store_dir: Path, game_id: str, backup_id: str) -> Path:
    return game_store_dir(store_dir, game_id) / f"{backup_id}.json"


def _hashes_map(files: list[dict]) -> dict[str, str]:
    return {str(item.get("path")): str(item.get("sha256", "")).lower() for item in files}


def load_zip_manifest(zip_path: Path) -> dict:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            raw = archive.read(MANIFEST_NAME)
        payload = json.loads(raw.decode("utf-8"))
    except Exception as error:
        raise ValueError("backup_corrupt") from error
    if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("files"), list):
        raise ValueError("backup_corrupt")
    for item in payload["files"]:
        if not isinstance(item, dict):
            raise ValueError("backup_corrupt")
        validate_relative_path(str(item.get("path", "")))
        item["path"] = "/".join(validate_relative_path(str(item["path"])))
        digest = str(item.get("sha256", "")).lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("backup_corrupt")
        item["sha256"] = digest
        item["size"] = int(item.get("size", 0))
    return payload


def _metadata_from_zip(zip_path: Path, store_dir: Path, game_id: str) -> dict:
    payload = load_zip_manifest(zip_path)
    return {
        "backup_id": payload.get("backup_id"),
        "game_id": game_id,
        "created_at": payload.get("created_at"),
        "label": payload.get("label", ""),
        "starred": bool(payload.get("starred", False)),
        "trigger": payload.get("trigger", "manual"),
        "total_size": int(payload.get("total_size", 0) or 0),
        "zip_size": zip_path.stat().st_size if zip_path.exists() else 0,
        "file_count": len(payload.get("files", [])),
        "files": payload.get("files", []),
    }


def list_backups(store_dir: Path, game_id: str) -> list[dict]:
    folder = game_store_dir(store_dir, game_id)
    result: list[dict] = []
    if not folder.is_dir():
        return result
    seen_ids: set[str] = set()
    for meta_path in sorted(folder.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        backup_id = str(meta.get("backup_id") or meta_path.stem)
        zip_path = backup_zip_path(store_dir, game_id, backup_id)
        if not zip_path.is_file():
            continue
        seen_ids.add(backup_id)
        files = meta.get("files")
        if not isinstance(files, list):
            try:
                files = load_zip_manifest(zip_path).get("files", [])
            except Exception:
                files = []
        result.append({
            "backup_id": backup_id,
            "game_id": str(game_id),
            "created_at": meta.get("created_at"),
            "label": meta.get("label", ""),
            "starred": bool(meta.get("starred", False)),
            "trigger": meta.get("trigger", "manual"),
            "total_size": int(meta.get("total_size", 0) or 0),
            "zip_size": zip_path.stat().st_size,
            "file_count": int(meta.get("file_count", len(files)) or 0),
            "files": files,
        })
    for zip_path in sorted(folder.glob("*.zip")):
        if zip_path.stem in seen_ids:
            continue
        try:
            result.append(_metadata_from_zip(zip_path, store_dir, game_id))
        except Exception:
            continue
    result.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("backup_id") or "")), reverse=True)
    return result


def latest_backup(store_dir: Path, game_id: str) -> dict | None:
    backups = list_backups(store_dir, game_id)
    return backups[0] if backups else None


def _remove_backup(store_dir: Path, game_id: str, backup_id: str) -> None:
    for path in (backup_zip_path(store_dir, game_id, backup_id), backup_meta_path(store_dir, game_id, backup_id)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def rotate_backups(store_dir: Path, game_id: str, keep_copies: int, protect: str = "") -> list[str]:
    keep = max(0, int(keep_copies))
    backups = list_backups(store_dir, game_id)
    unstarred = [item for item in backups if not item.get("starred")]
    deleted: list[str] = []
    for item in unstarred[keep:]:
        if str(item["backup_id"]) == protect:
            continue
        _remove_backup(store_dir, game_id, str(item["backup_id"]))
        deleted.append(str(item["backup_id"]))
    return deleted


def update_backup(store_dir: Path, game_id: str, backup_id: str, changes: dict) -> dict:
    zip_path = backup_zip_path(store_dir, game_id, backup_id)
    if not zip_path.is_file():
        raise ValueError("backup_missing")
    meta_path = backup_meta_path(store_dir, game_id, backup_id)
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = _metadata_from_zip(zip_path, store_dir, game_id)
    else:
        meta = _metadata_from_zip(zip_path, store_dir, game_id)
    meta.update(changes)
    meta["backup_id"] = str(backup_id)
    meta["game_id"] = str(game_id)
    atomic_write_json(meta_path, meta)
    return meta


def create_backup(
    root: Path,
    store_dir: Path,
    game_id: str,
    label: str = "",
    trigger: str = "manual",
    starred: bool = False,
    keep_copies: int | None = None,
    now: datetime | None = None,
    progress=None,
    protect: str = "",
) -> dict:
    root_path = Path(root).resolve()
    store = Path(store_dir)
    if not root_path.is_dir():
        raise ValueError("folder_not_found")
    entries, skipped = scan_tree(root_path, progress=progress)
    blocking = [item for item in skipped if item.get("reason") != "link"]
    if blocking:
        raise ValueError("file_changed")
    current_hashes = {rel: entry.sha256 for rel, entry in entries.items()}
    latest = latest_backup(store, game_id)
    if latest is not None and _hashes_map(latest.get("files", [])) == current_hashes:
        return {"created": False, "reason": "unchanged", "backup": latest}

    moment = now or datetime.now(timezone.utc)
    backup_id = f"{moment.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    folder = game_store_dir(store, game_id)
    folder.mkdir(parents=True, exist_ok=True)
    temp_zip = folder / f".tmp-{backup_id}.zip"
    manifest_files = [
        {"path": entry.path, "size": entry.size, "mtime_ns": entry.mtime_ns, "sha256": entry.sha256}
        for entry in sorted(entries.values(), key=lambda item: item.path.lower())
    ]
    manifest = {
        "version": 1,
        "backup_id": backup_id,
        "game_id": str(game_id),
        "created_at": utc_now_iso(moment),
        "label": str(label or ""),
        "starred": bool(starred),
        "trigger": str(trigger),
        "total_size": sum(entry.size for entry in entries.values()),
        "files": manifest_files,
    }
    try:
        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for index, entry in enumerate(sorted(entries.values(), key=lambda item: item.path.lower()), start=1):
                if progress:
                    progress(index, entry.path)
                source = safe_target_path(root_path, entry.path)
                local = time.localtime(entry.mtime_ns / 1_000_000_000)
                date_time = (max(1980, local.tm_year), local.tm_mon, local.tm_mday, local.tm_hour, local.tm_min, local.tm_sec)
                info = zipfile.ZipInfo(entry.path, date_time=date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                digest = hashlib.sha256()
                written = 0
                with source.open("rb") as source_handle, archive.open(info, "w", force_zip64=True) as dest:
                    for chunk in iter(lambda: source_handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                        written += len(chunk)
                        dest.write(chunk)
                if digest.hexdigest() != entry.sha256 or written != entry.size:
                    raise ValueError("file_changed")
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        with zipfile.ZipFile(temp_zip) as archive:
            if archive.testzip() is not None:
                raise ValueError("backup_corrupt")
            for item in manifest_files:
                digest = hashlib.sha256()
                with archive.open(item["path"]) as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != item["sha256"]:
                    raise ValueError("backup_corrupt")
        final_zip = backup_zip_path(store, game_id, backup_id)
        os.replace(temp_zip, final_zip)
    except Exception:
        try:
            temp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    meta = {
        **manifest,
        "zip_size": final_zip.stat().st_size,
        "file_count": len(manifest_files),
    }
    atomic_write_json(backup_meta_path(store, game_id, backup_id), meta)
    deleted = rotate_backups(store, game_id, keep_copies, protect) if keep_copies is not None else []
    return {"created": True, "backup": meta, "deleted": deleted, "skipped": skipped}


def _copy_to_temp_verified(source: Path, dest_dir: Path, expected_hash: str | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    temp = dest_dir / f".savekeeper-{uuid.uuid4().hex}.tmp"
    shutil.copyfile(source, temp)
    if expected_hash is not None and hash_file(temp) != expected_hash:
        temp.unlink(missing_ok=True)
        raise ValueError("backup_corrupt")
    return temp


def _install_file(source: Path, dest: Path, expected_hash: str) -> None:
    temp = _copy_to_temp_verified(source, dest.parent, expected_hash)
    try:
        os.replace(temp, dest)
    except PermissionError as error:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise PermissionError("file_locked") from error


def _move_to_removed(current: Path, removed_dest: Path, expected_hash: str | None = None) -> None:
    removed_dest.parent.mkdir(parents=True, exist_ok=True)
    if removed_dest.exists():
        raise ValueError("removed_exists")
    temp = _copy_to_temp_verified(current, removed_dest.parent, expected_hash)
    try:
        os.replace(temp, removed_dest)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        current.unlink()
    except PermissionError as error:
        raise PermissionError("file_locked") from error


def _validate_zip_entries(archive: zipfile.ZipFile, manifest: dict) -> None:
    expected = {item["path"] for item in manifest.get("files", [])}
    seen: set[str] = set()
    for info in archive.infolist():
        name = info.filename.replace("\\", "/")
        if name == MANIFEST_NAME:
            continue
        validate_relative_path(name)
        if name in seen:
            raise ValueError("backup_corrupt")
        seen.add(name)
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("path_unsafe")
        if not info.is_dir() and name not in expected:
            raise ValueError("backup_corrupt")
    if seen != expected:
        raise ValueError("backup_corrupt")


def restore_backup(
    root: Path,
    store_dir: Path,
    game_id: str,
    backup_id: str,
    label_for_safety: str = "",
    keep_copies: int | None = None,
    progress=None,
) -> dict:
    root_path = Path(root).resolve()
    store = Path(store_dir)
    zip_path = backup_zip_path(store, game_id, backup_id)
    if not zip_path.is_file():
        raise ValueError("backup_missing")
    manifest = load_zip_manifest(zip_path)
    store.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=".restore-", dir=str(store)))
    errors: list[dict] = []
    restored = 0
    removed_count = 0
    restore_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            if archive.testzip() is not None:
                raise ValueError("backup_corrupt")
            _validate_zip_entries(archive, manifest)
            for item in manifest.get("files", []):
                staged = staging_dir / Path(*validate_relative_path(item["path"]))
                staged.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with archive.open(item["path"]) as source, staged.open("wb") as dest:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
                        dest.write(chunk)
                if digest.hexdigest() != item["sha256"]:
                    raise ValueError("backup_corrupt")

        root_path.mkdir(parents=True, exist_ok=True)
        safety = create_backup(
            root_path,
            store,
            game_id,
            label=label_for_safety or "before-restore",
            trigger="pre_restore",
            keep_copies=keep_copies,
            protect=str(backup_id),
        )
        current_entries, _skipped = scan_tree(root_path)
        manifest_paths = {item["path"] for item in manifest.get("files", [])}
        removed_root = store / "removed" / restore_id

        for position, item in enumerate(manifest.get("files", []), start=1):
            rel = str(item["path"])
            if progress:
                progress(position, len(manifest.get("files", [])), rel)
            try:
                target = safe_target_path(root_path, rel)
                staged = staging_dir / Path(*validate_relative_path(rel))
                _install_file(staged, target, str(item["sha256"]))
                restored += 1
            except PermissionError:
                errors.append({"path": rel, "error": "file_locked"})
            except ValueError as error:
                errors.append({"path": rel, "error": str(error) or "path_unsafe"})
            except OSError:
                errors.append({"path": rel, "error": "file_locked"})

        for rel, entry in sorted(current_entries.items(), key=lambda pair: pair[0].lower()):
            if rel in manifest_paths:
                continue
            try:
                target = safe_target_path(root_path, rel)
                removed_dest = removed_root / Path(*validate_relative_path(rel))
                _move_to_removed(target, removed_dest, entry.sha256)
                removed_count += 1
            except PermissionError:
                errors.append({"path": rel, "error": "file_locked"})
            except ValueError as error:
                errors.append({"path": rel, "error": str(error) or "path_unsafe"})
            except OSError:
                errors.append({"path": rel, "error": "file_locked"})

        return {
            "restore_id": restore_id,
            "restored": restored,
            "removed_count": removed_count,
            "errors": errors,
            "safety_backup": safety.get("backup"),
            "safety_created": bool(safety.get("created")),
        }
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
