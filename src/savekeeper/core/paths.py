# -*- coding: utf-8 -*-
"""Проверка папок сохранений и безопасных относительных путей."""
from __future__ import annotations

import os
from pathlib import Path


def is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    try:
        return path.is_junction()
    except (AttributeError, OSError):
        return False


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _same_or_inside(path: Path, parent: Path) -> bool:
    return path == parent or _inside(path, parent)


def _same_or_ancestor(path: Path, other: Path) -> bool:
    return path == other or _inside(other, path)


def validate_saves_folder(path: str | Path, store_dir: str | Path | None = None, program_dir: str | Path | None = None) -> Path:
    candidate = Path(path)
    resolved = candidate.resolve()
    if str(resolved) == resolved.anchor:
        raise ValueError("folder_forbidden")

    home = Path.home().resolve()
    userprofile = Path(os.environ.get("USERPROFILE", str(home))).resolve()
    appdata = Path(os.environ.get("APPDATA", str(userprofile / "AppData" / "Roaming"))).resolve()
    localappdata = Path(os.environ.get("LOCALAPPDATA", str(userprofile / "AppData" / "Local"))).resolve()
    drive = Path(resolved.anchor)
    exact_forbidden = [
        drive / "Windows",
        drive / "Program Files",
        drive / "Program Files (x86)",
        home,
        home / "Desktop",
        home / "Documents",
        userprofile / "Desktop",
        userprofile / "Documents",
        appdata,
        localappdata,
        localappdata / "LocalLow",
        userprofile / "AppData" / "LocalLow",
    ]
    for forbidden in exact_forbidden:
        if resolved == forbidden.resolve():
            raise ValueError("folder_forbidden")
    for forbidden in exact_forbidden:
        if _same_or_ancestor(resolved, forbidden.resolve()):
            raise ValueError("folder_forbidden")

    for protected in (store_dir, program_dir):
        if protected is None:
            continue
        protected_resolved = Path(protected).resolve()
        if _same_or_inside(resolved, protected_resolved) or _same_or_ancestor(resolved, protected_resolved):
            raise ValueError("folder_forbidden")

    if not candidate.exists():
        raise ValueError("folder_not_found")
    if not candidate.is_dir():
        raise ValueError("folder_not_directory")
    if is_link_or_junction(candidate):
        raise ValueError("folder_forbidden")
    return resolved


def validate_relative_path(rel: str) -> tuple[str, ...]:
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise ValueError("path_unsafe")
    normalized = rel.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) > 1 and normalized[1] == ":"):
        raise ValueError("path_unsafe")
    parts = tuple(part for part in normalized.split("/") if part not in ("", "."))
    if not parts or any(part == ".." for part in parts):
        raise ValueError("path_unsafe")
    return parts


def safe_target_path(root: Path, rel: str) -> Path:
    parts = validate_relative_path(rel)
    resolved_root = Path(root).resolve()
    target = resolved_root.joinpath(*parts)
    current = resolved_root
    for part in parts:
        current = current / part
        if (current.exists() or current.is_symlink()) and is_link_or_junction(current):
            raise ValueError("path_unsafe")
    if target.parent.exists():
        try:
            target.parent.resolve().relative_to(resolved_root)
        except ValueError as error:
            raise ValueError("path_unsafe") from error
    if target.exists() and is_link_or_junction(target):
        raise ValueError("path_unsafe")
    return target
