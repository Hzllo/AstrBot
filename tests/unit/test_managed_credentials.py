"""Account resets use only the previous installation's own credential references."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from astrbot.utils import managed_credentials

TMS_KEY = "a" * 64 + "-" + "b" * 64
KUNYUN_REF = "c" * 32
TMS = ("HaulBot/" + TMS_KEY, "session")
KUNYUN = ("HaulBot/Kunyun/" + KUNYUN_REF, "haulbot_kunyun")


def save_references(data, tms=TMS_KEY, kunyun=KUNYUN_REF):
    with closing(sqlite3.connect(data / "data_v4.db")) as db, db:
        db.execute("CREATE TABLE preferences (scope, scope_id, key, value)")
        db.execute(
            "INSERT INTO preferences VALUES ('global','global','dashboard_tms_account',?)",
            (json.dumps({"val": {"_credential": tms}}),),
        )
    (data / "config" / "haulbot_kunyun_config.json").write_text(
        json.dumps({"kunyun_ref": kunyun}), encoding="utf-8-sig"
    )


@pytest.fixture
def vault(monkeypatch):
    stored = {TMS, KUNYUN, ("unrelated", "user")}
    backend = Mock()
    backend.get_password.side_effect = lambda *key: True if key in stored else None
    backend.delete_password.side_effect = lambda *key: stored.remove(key)
    monkeypatch.setattr(managed_credentials, "native_vault", lambda: backend)
    return backend, stored


def test_reset_can_retry_after_a_locked_vault(temp_data_dir, vault):
    backend, stored = vault
    save_references(temp_data_dir)
    remove = backend.delete_password.side_effect
    backend.delete_password.side_effect = PermissionError("private details")
    with pytest.raises(RuntimeError, match="credential") as error:
        managed_credentials.clear_managed_credentials(temp_data_dir)
    assert "private details" not in str(error.value)
    backend.delete_password.side_effect = remove
    managed_credentials.clear_managed_credentials(temp_data_dir)
    managed_credentials.clear_managed_credentials(temp_data_dir)
    assert stored == {("unrelated", "user")}


def test_no_vault_access_without_valid_references(temp_data_dir, vault):
    backend, _ = vault
    managed_credentials.clear_managed_credentials(temp_data_dir)
    save_references(temp_data_dir, "Kunyun/" + KUNYUN_REF, "../" + TMS_KEY)
    managed_credentials.clear_managed_credentials(temp_data_dir)
    assert not backend.mock_calls


def test_reset_does_not_follow_external_references(
    temp_data_dir, tmp_path, vault, require_symlink
):
    backend, _ = vault
    external = tmp_path / "external"
    (external / "config").mkdir(parents=True)
    save_references(external)
    (temp_data_dir / "data_v4.db").symlink_to(external / "data_v4.db")
    (temp_data_dir / "config").rmdir()
    (temp_data_dir / "config").symlink_to(external / "config", target_is_directory=True)
    managed_credentials.clear_managed_credentials(temp_data_dir)
    assert not backend.mock_calls
