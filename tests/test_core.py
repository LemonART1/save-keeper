# -*- coding: utf-8 -*-
"""Tests for Save Keeper core on temporary folders."""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from savekeeper import shell
from savekeeper.core.paths import validate_saves_folder
from savekeeper.core.service import SaveKeeperService
from savekeeper.core.store import (
    backup_zip_path,
    create_backup,
    list_backups,
    restore_backup,
    rotate_backups,
    update_backup,
)

NOW = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)


def write(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


@pytest.fixture()
def saves(tmp_path):
    root = tmp_path / "saves"
    write(root / "profile.dat", b"profile-v1" * 40)
    write(root / "world" / "map.dat", b"map-v1" * 40)
    return root, tmp_path / "store"


def test_copy_and_restore_byte_for_byte(saves):
    root, store = saves
    original = tree_hashes(root)
    created = create_backup(root, store, "game1", now=NOW)
    assert created["created"] is True
    write(root / "profile.dat", b"profile-v2" * 40)
    write(root / "extra.dat", b"extra mod file")
    (root / "world" / "map.dat").unlink()
    result = restore_backup(root, store, "game1", created["backup"]["backup_id"], label_for_safety="before restore")
    assert result["errors"] == []
    assert tree_hashes(root) == original
    assert list((store / "removed" / result["restore_id"]).rglob("extra.dat"))


def test_copy_not_created_without_changes(saves):
    root, store = saves
    first = create_backup(root, store, "game1", now=NOW)
    second = create_backup(root, store, "game1", now=NOW + timedelta(hours=1))
    assert first["created"] is True
    assert second["created"] is False
    assert second["reason"] == "unchanged"
    assert len(list_backups(store, "game1")) == 1


def test_watcher_waits_for_silence_with_fake_clock(tmp_path):
    root = tmp_path / "saves"
    write(root / "save.dat", b"v1" * 100)
    store = tmp_path / "store"
    service = SaveKeeperService(tmp_path / "data", store_dir=store, program_dir=tmp_path / "program")
    game = service.add_game(root, game_id="game1")
    create_backup(root, store, "game1", now=NOW)
    start = NOW + timedelta(hours=1)
    service.watch_tick(start)  # baseline from latest backup
    write(root / "save.dat", b"v2" * 100)
    service.watch_tick(start)
    assert len(list_backups(store, "game1")) == 1
    service.watch_tick(start + timedelta(seconds=10))
    assert len(list_backups(store, "game1")) == 1
    created = service.watch_tick(start + timedelta(seconds=25))
    assert len(created) == 1
    assert len(list_backups(store, "game1")) == 2
    assert game["id"] == "game1"


def test_rotation_keeps_starred(saves):
    root, store = saves
    ids = []
    for index in range(5):
        write(root / "profile.dat", f"version-{index}".encode() * 30)
        result = create_backup(root, store, "game1", now=NOW + timedelta(hours=index))
        ids.append(result["backup"]["backup_id"])
    update_backup(store, "game1", ids[0], {"starred": True})
    deleted = rotate_backups(store, "game1", 2)
    remaining = {item["backup_id"] for item in list_backups(store, "game1")}
    assert remaining == {ids[0], ids[3], ids[4]}
    assert set(deleted) == {ids[1], ids[2]}


def test_restore_makes_safety_copy_first(saves):
    root, store = saves
    first = create_backup(root, store, "game1", now=NOW)
    write(root / "profile.dat", b"profile-v2" * 40)
    v2_hashes = tree_hashes(root)
    result = restore_backup(root, store, "game1", first["backup"]["backup_id"], label_for_safety="before restore")
    assert result["safety_created"] is True
    safety = result["safety_backup"]
    assert safety["trigger"] == "pre_restore"
    assert {item["path"]: item["sha256"] for item in safety["files"]} == v2_hashes


def test_corrupt_zip_does_not_touch_files(saves):
    root, store = saves
    created = create_backup(root, store, "game1", now=NOW)
    write(root / "profile.dat", b"current-v2" * 40)
    before = tree_hashes(root)
    backup_zip_path(store, "game1", created["backup"]["backup_id"]).write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="backup_corrupt"):
        restore_backup(root, store, "game1", created["backup"]["backup_id"])
    assert tree_hashes(root) == before


def test_harmful_zip_path_rejected(saves, tmp_path):
    root, store = saves
    folder = store / "game1"
    folder.mkdir(parents=True, exist_ok=True)
    bad_id = "badpath1"
    manifest = {
        "version": 1,
        "backup_id": bad_id,
        "game_id": "game1",
        "created_at": "2026-01-10T12:00:00Z",
        "label": "",
        "starred": False,
        "trigger": "manual",
        "total_size": 4,
        "files": [{"path": "../evil.txt", "size": 4, "mtime_ns": 0, "sha256": "0" * 64}],
    }
    with zipfile.ZipFile(folder / f"{bad_id}.zip", "w") as archive:
        archive.writestr(".savekeeper/manifest.json", json.dumps(manifest))
        archive.writestr("../evil.txt", b"evil")
    with pytest.raises(ValueError):
        restore_backup(root, store, "game1", bad_id)
    assert not (tmp_path / "evil.txt").exists()


def test_forbidden_folders(tmp_path):
    store = tmp_path / "store"
    program = tmp_path / "program"
    with pytest.raises(ValueError, match="folder_forbidden"):
        validate_saves_folder("C:\\", store_dir=store, program_dir=program)
    with pytest.raises(ValueError, match="folder_forbidden"):
        validate_saves_folder(Path("C:\\Windows"), store_dir=store, program_dir=program)
    with pytest.raises(ValueError, match="folder_forbidden"):
        validate_saves_folder(Path.home(), store_dir=store, program_dir=program)
    appdata = Path.home() / "AppData" / "Roaming"
    with pytest.raises(ValueError, match="folder_forbidden"):
        validate_saves_folder(appdata, store_dir=store, program_dir=program)
    with pytest.raises(ValueError, match="folder_forbidden"):
        validate_saves_folder(Path.home() / "Documents", store_dir=store, program_dir=program)


def test_cyrillic_and_spaces(tmp_path):
    root = tmp_path / "мои сохранения"
    write(root / "профиль" / "игрок.dat", b"cyrillic save" * 20)
    store = tmp_path / "хранилище"
    created = create_backup(root, store, "игра", now=NOW)
    assert created["created"] is True
    write(root / "профиль" / "игрок.dat", b"changed")
    result = restore_backup(root, store, "игра", created["backup"]["backup_id"])
    assert result["errors"] == []
    assert (root / "профиль" / "игрок.dat").read_bytes() == b"cyrillic save" * 20


def test_server_without_token_answers_403(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    server = shell.make_server(web, {"ping2": lambda body: {"ok": True}}, "secret-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_port
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/ping2",
            data=b"{}",
            headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        assert raised.value.code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_strings_have_same_keys_in_both_languages():
    import re

    text = (Path(__file__).resolve().parents[1] / "src" / "savekeeper" / "web" / "strings.js").read_text(encoding="utf-8")
    en_block = text.split("en: {", 1)[1].split("\n  },", 1)[0]
    ru_block = text.split("ru: {", 1)[1].rsplit("\n  },", 1)[0]
    en_keys = re.findall(r"^\s{4}(\w+):", en_block, flags=re.M)
    ru_keys = re.findall(r"^\s{4}(\w+):", ru_block, flags=re.M)
    assert en_keys == ru_keys
    assert len(en_keys) > 40
    assert all(en_keys)
