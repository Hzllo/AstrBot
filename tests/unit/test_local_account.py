import json
from pathlib import Path

import pytest

from astrbot.utils import local_account


def test_upgrade_replaces_only_managed_data_once(desktop_root: Path, require_symlink):
    home = desktop_root
    data = home / "data"
    for folder in (
        "config",
        "plugin_data",
        "workspaces",
        "backups",
        "knowledge_base",
        "temp",
    ):
        (data / folder).mkdir(parents=True)
        (data / folder / "old").touch()
    (home / "logs").mkdir()
    (home / "logs" / "old.log").touch()
    outside = home.parent / "documents"
    outside.mkdir()
    (outside / "keep").touch()
    (data / "workspaces" / "linked").symlink_to(outside, target_is_directory=True)
    (home / "keep").touch()

    local_account.reset_local_data()

    marker = data / "account-owner.json"
    assert list(data.iterdir()) == [marker]
    assert "owner" not in json.loads(marker.read_text())
    assert not (home / "logs" / "old.log").exists()
    assert (home / "keep").exists() and (outside / "keep").exists()
    (data / "new").touch()
    local_account.reset_local_data()
    assert (data / "new").exists()


def test_reset_failure_keeps_credential_references_and_retries(
    desktop_root, monkeypatch
):
    data = desktop_root / "data"
    data.mkdir(parents=True)
    old = data / "data_v4.db"
    old.touch()

    def locked(directory: Path) -> None:
        assert directory == data and old.is_file()
        raise RuntimeError("locked")

    with monkeypatch.context() as patch:
        patch.setattr(local_account, "clear_managed_credentials", locked)
        with pytest.raises(RuntimeError, match="locked"):
            local_account.reset_local_data()
    assert old.is_file() and not (data / "account-owner.json").exists()
    local_account.reset_local_data()
    assert not old.exists() and (data / "account-owner.json").is_file()


def test_reset_rejects_an_external_root(desktop_root, monkeypatch):
    external = desktop_root.parent / ".astrbot"
    (external / "data").mkdir(parents=True)
    (external / "data" / "keep").touch()
    monkeypatch.setenv("ASTRBOT_ROOT", str(external))
    with pytest.raises(ValueError):
        local_account.reset_local_data()
    assert (external / "data" / "keep").is_file()


def test_failed_owner_write_leaves_no_temporary_file(desktop_root, monkeypatch):
    def fail(*_):
        raise OSError

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        local_account.reset_local_data()
    assert not list((desktop_root / "data").iterdir())
