# -*- coding: utf-8 -*-
"""Сервис игр, настроек, фоновых копий и watcher."""
from __future__ import annotations

import hashlib
import os
import sys
import threading
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .paths import is_link_or_junction, validate_saves_folder
from .store import (
    atomic_write_json,
    create_backup,
    latest_backup,
    list_backups,
    restore_backup,
    rotate_backups,
    scan_tree,
    update_backup,
    utc_now_iso,
)


def default_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return base / "save-keeper"


def default_program_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    parents = Path(__file__).resolve().parents
    if len(parents) > 3 and parents[2].name == "src":
        return parents[3]
    return parents[1]


@dataclass
class Job:
    id: str
    kind: str
    game_id: str | None = None
    phase: str = "running"
    current: int = 0
    total: int = 0
    path: str = ""
    error: str = ""
    result: dict = field(default_factory=dict)
    thread: threading.Thread | None = None


def _hashes(files: list[dict]) -> dict[str, str]:
    return {str(item.get("path")): str(item.get("sha256", "")).lower() for item in files}


def _diff_counts(current: list[dict], previous: list[dict] | None) -> dict:
    if previous is None:
        return {"added": len(current), "changed": 0, "removed": 0, "total": len(current)}
    old = _hashes(previous)
    new = _hashes(current)
    added = sum(1 for path in new if path not in old)
    removed = sum(1 for path in old if path not in new)
    changed = sum(1 for path in new if path in old and new[path] != old[path])
    return {"added": added, "changed": changed, "removed": removed, "total": added + changed + removed}


def _has_file_fast(path: Path, max_entries: int = 250) -> bool:
    seen = 0
    for current, dirnames, filenames in os.walk(path, topdown=True, followlinks=False):
        current_path = Path(current)
        depth = len(current_path.relative_to(path).parts) if current_path != path else 0
        dirnames[:] = [
            name for name in dirnames
            if not is_link_or_junction(current_path / name) and depth < 3
        ]
        if filenames:
            return True
        seen += len(dirnames) + len(filenames)
        if seen > max_entries:
            return False
    return False


class SaveKeeperService:
    def __init__(self, data_dir: Path, store_dir: Path | None = None, program_dir: Path | None = None, now_func=None):
        self.data_dir = Path(data_dir)
        self.program_dir = Path(program_dir) if program_dir is not None else default_program_dir()
        self.now_func = now_func or (lambda: datetime.now(timezone.utc))
        self.settings_file = self.data_dir / "settings.json"
        self.games_file = self.data_dir / "games.json"
        self._load_settings()
        if store_dir is not None:
            self.settings["store_dir"] = str(Path(store_dir))
        self.store_dir = Path(self.settings["store_dir"])
        self._games = self._load_games()
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._baselines: dict[str, dict[str, str]] = {}
        self._pending: dict[str, tuple[dict[str, str], datetime]] = {}
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None

    def _load_settings(self) -> None:
        defaults = {"store_dir": str(self.data_dir / "store"), "keep_copies": 30}
        try:
            import json

            parsed = json.loads(self.settings_file.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                defaults.update(parsed)
        except Exception:
            pass
        self.settings = defaults

    def _save_settings(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.settings_file, self.settings)
        self.store_dir = Path(self.settings["store_dir"])

    def _load_games(self) -> list[dict]:
        try:
            import json

            payload = json.loads(self.games_file.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [item for item in payload if isinstance(item, dict) and item.get("id") and item.get("path")]
        except Exception:
            pass
        return []

    def _save_games(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.games_file, self._games)

    def _find_game(self, game_id: str) -> dict:
        for game in self._games:
            if str(game.get("id")) == str(game_id):
                return game
        raise ValueError("unknown_game")

    def add_game(self, path: str | Path, name: str | None = None, game_id: str | None = None) -> dict:
        resolved = validate_saves_folder(path, store_dir=self.store_dir, program_dir=self.program_dir)
        for game in self._games:
            try:
                if Path(game.get("path", "")).resolve() == resolved:
                    return self._public_game(game)
            except OSError:
                continue
        gid = game_id or hashlib.sha256(str(resolved).lower().encode("utf-8")).hexdigest()[:12]
        game = {
            "id": gid,
            "name": (name or "").strip() or resolved.name or str(resolved),
            "path": str(resolved),
            "created_at": utc_now_iso(self.now_func()),
        }
        self._games.append(game)
        self._save_games()
        return self._public_game(game)

    def _public_game(self, game: dict) -> dict:
        item = deepcopy(game)
        backups = list_backups(self.store_dir, str(game["id"]))
        item["backup_count"] = len(backups)
        item["latest_backup_at"] = backups[0].get("created_at") if backups else None
        item["total_backup_size"] = sum(int(item2.get("zip_size", 0) or 0) for item2 in backups)
        return item

    def list_games(self) -> list[dict]:
        return [self._public_game(game) for game in self._games]

    def settings_state(self) -> dict:
        return {"store_dir": str(self.store_dir), "keep_copies": int(self.settings.get("keep_copies", 30))}

    def save_settings(self, store_dir: str | None = None, keep_copies: int | None = None) -> dict:
        if store_dir:
            candidate = Path(store_dir)
            if candidate.exists() and not candidate.is_dir():
                raise ValueError("folder_not_directory")
            resolved = candidate.resolve()
            for game in self._games:
                saves = Path(game["path"]).resolve()
                if resolved == saves or saves in resolved.parents or resolved in saves.parents:
                    raise ValueError("folder_forbidden")
            self.settings["store_dir"] = str(candidate)
        if keep_copies is not None:
            keep = int(keep_copies)
            if keep < 1 or keep > 500:
                raise ValueError("invalid_keep_copies")
            self.settings["keep_copies"] = keep
        self._save_settings()
        self._baselines.clear()
        self._pending.clear()
        if keep_copies is not None:
            for game in list(self._games):
                rotate_backups(self.store_dir, str(game["id"]), int(self.settings["keep_copies"]))
        return self.settings_state()

    def backups_for_game(self, game_id: str) -> list[dict]:
        backups = list_backups(self.store_dir, str(game_id))
        enriched = []
        for index, backup in enumerate(backups):
            previous = backups[index + 1] if index + 1 < len(backups) else None
            item = {key: value for key, value in backup.items() if key != "files"}
            item["changes"] = _diff_counts(backup.get("files", []), previous.get("files", []) if previous else None)
            enriched.append(item)
        return enriched

    def state(self, game_id: str | None = None) -> dict:
        games = self.list_games()
        selected = None
        for game in games:
            if str(game["id"]) == str(game_id):
                selected = game
                break
        if selected is None and games:
            selected = games[0]
        result = {
            "games": games,
            "selected": selected,
            "backups": [],
            "settings": self.settings_state(),
            "watching": bool(self._watch_thread and self._watch_thread.is_alive()),
        }
        if selected is not None:
            result["backups"] = self.backups_for_game(str(selected["id"]))
        return result

    def suggestions(self, query: str = "") -> list[dict]:
        home = Path.home()
        userprofile = Path(os.environ.get("USERPROFILE", str(home)))
        appdata = Path(os.environ.get("APPDATA", str(userprofile / "AppData" / "Roaming")))
        localappdata = Path(os.environ.get("LOCALAPPDATA", str(userprofile / "AppData" / "Local")))
        roots = [
            ("documents_games", home / "Documents" / "My Games"),
            ("saved_games", home / "Saved Games"),
            ("appdata_roaming", appdata),
            ("appdata_local", localappdata),
            ("local_low", localappdata / "LocalLow"),
        ]
        needle = str(query or "").lower().strip()
        result: list[dict] = []
        for root_key, root in roots:
            if not root.is_dir():
                continue
            try:
                children = sorted([child for child in root.iterdir() if child.is_dir() and not is_link_or_junction(child)], key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if needle and needle not in child.name.lower() and needle not in str(child).lower():
                    continue
                if not _has_file_fast(child):
                    continue
                result.append({"name": child.name, "path": str(child), "root": root_key})
                if len(result) >= 250:
                    return result
        return result

    # Watcher

    def _baseline_for(self, game: dict, current: dict[str, str]) -> dict[str, str]:
        gid = str(game["id"])
        if gid not in self._baselines:
            latest = latest_backup(self.store_dir, gid)
            self._baselines[gid] = _hashes(latest.get("files", [])) if latest else {}
        return self._baselines[gid]

    def watch_tick(self, now: datetime | None = None) -> list[dict]:
        moment = now or self.now_func()
        created = []
        for game in list(self._games):
            gid = str(game["id"])
            try:
                entries, skipped = scan_tree(Path(game["path"]))
            except Exception:
                continue
            # пустая или пропавшая папка (отключили диск) копию не создаёт
            if not entries or any(item.get("reason") not in ("link",) for item in skipped):
                self._pending.pop(gid, None)
                continue
            current = {rel: entry.sha256 for rel, entry in entries.items()}
            baseline = self._baseline_for(game, current)
            if current == baseline:
                self._pending.pop(gid, None)
                continue
            pending = self._pending.get(gid)
            if pending is None or pending[0] != current:
                self._pending[gid] = (current, moment)
                continue
            if moment - pending[1] >= timedelta(seconds=20):
                try:
                    result = create_backup(
                        Path(game["path"]),
                        self.store_dir,
                        gid,
                        trigger="auto",
                        keep_copies=int(self.settings.get("keep_copies", 30)),
                        now=moment,
                    )
                except Exception:
                    self._pending.pop(gid, None)
                    continue
                if result.get("created"):
                    self._baselines[gid] = _hashes(result["backup"].get("files", []))
                    created.append(result["backup"])
                else:
                    self._baselines[gid] = current
                self._pending.pop(gid, None)
        return created

    def start_watcher(self, poll_seconds: float = 5.0) -> None:
        if self._watch_thread and self._watch_thread.is_alive():
            return
        self._watch_stop.clear()

        def loop() -> None:
            while not self._watch_stop.wait(poll_seconds):
                try:
                    self.watch_tick()
                except Exception:
                    pass

        self._watch_thread = threading.Thread(target=loop, daemon=True)
        self._watch_thread.start()

    def stop_watcher(self) -> None:
        self._watch_stop.set()
        if self._watch_thread:
            self._watch_thread.join(timeout=2)
            self._watch_thread = None

    # Jobs

    def _new_job(self, kind: str, game_id: str | None = None) -> Job:
        job = Job(id=hashlib.sha256(f"{kind}-{self.now_func().isoformat()}-{threading.get_ident()}".encode()).hexdigest()[:16], kind=kind, game_id=game_id)
        with self._lock:
            self.jobs[job.id] = job
        return job

    def job_status(self, job_id: str) -> dict:
        with self._lock:
            job = self.jobs.get(str(job_id))
        if job is None:
            raise ValueError("job_not_found")
        return {
            "id": job.id,
            "kind": job.kind,
            "game_id": job.game_id,
            "phase": job.phase,
            "current": job.current,
            "total": job.total,
            "path": job.path,
            "error": job.error,
            "result": job.result,
        }

    def _progress(self, job: Job, current: int, total: int | None = None, path: str = "") -> None:
        job.current = int(current)
        if total is not None:
            job.total = int(total)
        job.path = str(path)

    def backup_now(self, game_id: str, label: str = "", trigger: str = "manual") -> dict:
        game = self._find_game(game_id)
        job = self._new_job("backup", str(game["id"]))

        def work() -> None:
            try:
                result = create_backup(
                    Path(game["path"]),
                    self.store_dir,
                    str(game["id"]),
                    label=str(label or ""),
                    trigger=trigger,
                    keep_copies=int(self.settings.get("keep_copies", 30)),
                    now=self.now_func(),
                    progress=lambda current, path: self._progress(job, current, 0, path),
                )
                job.phase = "done"
                job.result = {"created": bool(result.get("created")), "reason": result.get("reason", ""), "backup_id": (result.get("backup") or {}).get("backup_id")}
                if result.get("created"):
                    self._baselines[str(game["id"])] = _hashes(result["backup"].get("files", []))
                    self._pending.pop(str(game["id"]), None)
            except Exception as error:
                job.phase = "error"
                job.error = str(error) or "backup_failed"

        job.thread = threading.Thread(target=work, daemon=True)
        job.thread.start()
        return self.job_status(job.id)

    def restore(self, game_id: str, backup_id: str, safety_label: str = "") -> dict:
        game = self._find_game(game_id)
        job = self._new_job("restore", str(game["id"]))

        def work() -> None:
            try:
                result = restore_backup(
                    Path(game["path"]),
                    self.store_dir,
                    str(game["id"]),
                    str(backup_id),
                    label_for_safety=str(safety_label or ""),
                    keep_copies=int(self.settings.get("keep_copies", 30)),
                    progress=lambda current, total, path: self._progress(job, current, total, path),
                )
                job.phase = "done"
                job.result = result
                latest = latest_backup(self.store_dir, str(game["id"]))
                if latest:
                    self._baselines[str(game["id"])] = _hashes(latest.get("files", []))
                self._pending.pop(str(game["id"]), None)
            except Exception as error:
                job.phase = "error"
                job.error = str(error) or "restore_failed"

        job.thread = threading.Thread(target=work, daemon=True)
        job.thread.start()
        return self.job_status(job.id)

    def set_starred(self, game_id: str, backup_id: str, starred: bool) -> dict:
        return update_backup(self.store_dir, str(game_id), str(backup_id), {"starred": bool(starred)})

    def set_label(self, game_id: str, backup_id: str, label: str) -> dict:
        return update_backup(self.store_dir, str(game_id), str(backup_id), {"label": str(label or "")})


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def create_demo_service(data_dir: Path) -> SaveKeeperService:
    data_dir = Path(data_dir)
    service = SaveKeeperService(data_dir, store_dir=data_dir / "store")
    games_root = data_dir / "games"
    now = datetime.now(timezone.utc)

    valley = games_root / "Sample Valley" / "saves"
    _write(valley / "player.dat", b"VALLEY-PLAYER-V1" * 40)
    _write(valley / "world" / "farm.dat", b"VALLEY-FARM-V1" * 40)
    _write(valley / "settings.ini", b"volume=8\n")
    valley_game = service.add_game(valley, game_id="sample-valley", name="Sample Valley")
    create_backup(valley, service.store_dir, str(valley_game["id"]), label="", trigger="manual", now=now - timedelta(days=2, hours=3))
    _write(valley / "player.dat", b"VALLEY-PLAYER-V2" * 40)
    _write(valley / "world" / "farm.dat", b"VALLEY-FARM-V2" * 40)
    _write(valley / "notes.txt", b"boss notes\n")
    create_backup(valley, service.store_dir, str(valley_game["id"]), label="before boss", trigger="manual", starred=True, now=now - timedelta(days=1, hours=2))
    _write(valley / "player.dat", b"VALLEY-PLAYER-V3" * 40)
    _write(valley / "world" / "farm.dat", b"VALLEY-FARM-V3" * 40)
    create_backup(valley, service.store_dir, str(valley_game["id"]), trigger="auto", now=now - timedelta(hours=2))
    _write(valley / "player.dat", b"VALLEY-PLAYER-V4" * 40)
    create_backup(valley, service.store_dir, str(valley_game["id"]), trigger="auto", now=now - timedelta(minutes=20))

    harbor = games_root / "Clean Harbor" / "Saved Games"
    _write(harbor / "profile.dat", b"HARBOR-PROFILE" * 40)
    _write(harbor / "progress.dat", b"HARBOR-PROGRESS" * 40)
    harbor_game = service.add_game(harbor, game_id="clean-harbor", name="Clean Harbor")
    create_backup(harbor, service.store_dir, str(harbor_game["id"]), trigger="manual", now=now - timedelta(days=3))
    _write(harbor / "progress.dat", b"HARBOR-PROGRESS-2" * 40)
    create_backup(harbor, service.store_dir, str(harbor_game["id"]), trigger="auto", now=now - timedelta(hours=5))

    farm = games_root / "New Farm" / "saves"
    _write(farm / "farmer.dat", b"NEW-FARM" * 30)
    service.add_game(farm, game_id="new-farm", name="New Farm")

    for game in service._games:
        entries, _skipped = scan_tree(Path(game["path"]))
        service._baselines[str(game["id"])] = {rel: entry.sha256 for rel, entry in entries.items()}
    return service
