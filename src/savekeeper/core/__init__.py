# -*- coding: utf-8 -*-
"""Core logic of Save Keeper. No UI dependencies."""

from .paths import validate_saves_folder, validate_relative_path
from .service import SaveKeeperService, create_demo_service, default_data_dir, default_program_dir
from .store import create_backup, list_backups, restore_backup, scan_tree

__all__ = [
    "SaveKeeperService",
    "create_backup",
    "create_demo_service",
    "default_data_dir",
    "default_program_dir",
    "list_backups",
    "restore_backup",
    "scan_tree",
    "validate_relative_path",
    "validate_saves_folder",
]
