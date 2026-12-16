# -*- coding: utf-8 -*-
"""Точка входа Save Keeper: handlers поверх shell-каркаса, watcher и serve-only."""
from __future__ import annotations

import argparse
import os
import secrets
import tempfile
import threading
from pathlib import Path

from . import shell
from .core.service import SaveKeeperService, create_demo_service, default_data_dir


def build_handlers(service: SaveKeeperService) -> dict:
    def pick_game_folder(body: dict) -> dict:
        path = shell.pick_folder(str(body.get("title") or "Select a saves folder"))
        return {"path": path}

    def pick_store_folder(body: dict) -> dict:
        path = shell.pick_folder(str(body.get("title") or "Select a storage folder"))
        return {"path": path}

    def open_folder(body: dict) -> dict:
        path = Path(str(body.get("path") or ""))
        if not path.is_dir():
            raise ValueError("folder_not_found")
        os.startfile(str(path))  # noqa: S606, локальная папка сохранений
        return {}

    return {
        "state": lambda body: service.state(body.get("game_id")),
        "suggestions": lambda body: {"suggestions": service.suggestions(str(body.get("query") or ""))},
        "add_game": lambda body: {"game": service.add_game(str(body.get("path") or ""), name=str(body.get("name") or "")), "state": service.state()},
        "pick_game_folder": pick_game_folder,
        "pick_store_folder": pick_store_folder,
        "open_folder": open_folder,
        "backup_now": lambda body: service.backup_now(str(body.get("game_id") or ""), str(body.get("label") or "")),
        "restore_backup": lambda body: service.restore(str(body.get("game_id") or ""), str(body.get("backup_id") or ""), str(body.get("safety_label") or "")),
        "set_starred": lambda body: {"backup": service.set_starred(str(body.get("game_id") or ""), str(body.get("backup_id") or ""), bool(body.get("starred")))},
        "set_label": lambda body: {"backup": service.set_label(str(body.get("game_id") or ""), str(body.get("backup_id") or ""), str(body.get("label") or ""))},
        "job_status": lambda body: service.job_status(str(body.get("job_id") or "")),
        "save_settings": lambda body: {"settings": service.save_settings(body.get("store_dir"), body.get("keep_copies")), "state": service.state(body.get("game_id"))},
    }


def run_app(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="savekeeper")
    parser.add_argument("--demo", action="store_true", help="Open with invented demo games in a temporary folder")
    parser.add_argument("--serve-only", action="store_true", help="Print the local URL and do not open a window")
    args = parser.parse_args(argv)

    web_dir = Path(__file__).resolve().parent / "web"
    temp_root: Path | None = None
    service: SaveKeeperService | None = None
    try:
        if args.demo:
            temp_root = Path(tempfile.mkdtemp(prefix="savekeeper-demo-"))
            service = create_demo_service(temp_root)
        else:
            service = SaveKeeperService(default_data_dir())
        service.start_watcher()
        handlers = build_handlers(service)

        if args.serve_only:
            title = "SaveKeeper"
            settings = Path(os.environ.get("LOCALAPPDATA", ".")) / title / "lang.txt"
            all_handlers = {"lang": shell.language_handler(settings), **handlers}
            token = secrets.token_urlsafe(24)
            server = shell.make_server(web_dir, all_handlers, token)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            print(f"http://127.0.0.1:{server.server_port}/?t={token}", flush=True)
            try:
                thread.join()
            except KeyboardInterrupt:
                pass
            finally:
                server.shutdown()
        else:
            shell.run(web_dir, handlers, title="SaveKeeper")
        return 0
    finally:
        if service is not None:
            service.stop_watcher()
        if temp_root is not None:
            import shutil

            shutil.rmtree(temp_root, ignore_errors=True)


def main() -> int:
    return run_app()


if __name__ == "__main__":
    raise SystemExit(main())
