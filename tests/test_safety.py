import shutil

import pytest

from savekeeper.core.service import SaveKeeperService


def wait(service, job):
    service.jobs[job["id"]].thread.join(30)
    return service.job_status(job["id"])


def setup(tmp_path):
    saves = tmp_path / "saves"
    saves.mkdir()
    (saves / "slot.sav").write_bytes(b"one")
    service = SaveKeeperService(tmp_path / "data", program_dir=tmp_path / "program")
    return service, saves, service.add_game(saves)["id"]


def test_store_cannot_overlap_saves(tmp_path):
    service, saves, _ = setup(tmp_path)
    for bad in (saves / "copies", tmp_path):
        with pytest.raises(ValueError):
            service.save_settings(store_dir=str(bad))


def test_missing_folder_makes_no_copy(tmp_path):
    service, saves, game_id = setup(tmp_path)
    wait(service, service.backup_now(game_id))
    shutil.rmtree(saves)
    service.watch_tick()
    assert wait(service, service.backup_now(game_id))["error"] == "folder_not_found"
    assert len(service.backups_for_game(game_id)) == 1


def test_restored_copy_survives_rotation(tmp_path):
    service, saves, game_id = setup(tmp_path)
    wait(service, service.backup_now(game_id))
    first = service.backups_for_game(game_id)[0]["backup_id"]
    service.save_settings(keep_copies=1)
    (saves / "slot.sav").write_bytes(b"two")
    wait(service, service.restore(game_id, first))
    assert (saves / "slot.sav").read_bytes() == b"one"
    assert first in [item["backup_id"] for item in service.backups_for_game(game_id)]
