"""Native credentials shared by login, connectors and pre-start data removal."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from keyring.backend import KeyringBackend

TMS_ACCOUNT_SNAPSHOT_KEY = "dashboard_tms_account"
TMS_PENDING_REMOVAL = "dashboard_tms_pending_removal"
TMS_SERVICE = "HaulBot/"
TMS_ACCOUNT = "session"
KUNYUN_SERVICE = "HaulBot/Kunyun/"
KUNYUN_PLUGIN = "haulbot_kunyun"


def native_vault() -> KeyringBackend:
    """Select a native backend explicitly. Third-party backends may use plaintext."""
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def delete_credential(service: str, account: str) -> None:
    """A missing credential is already cleared. A locked vault must be retried."""
    try:
        vault = native_vault()
        if vault.get_password(service, account) is not None:
            vault.delete_password(service, account)
            if vault.get_password(service, account) is not None:
                raise RuntimeError
    except Exception:
        raise RuntimeError("Could not clear a managed credential.") from None


def _session_keys(database: Path) -> list[str]:
    # Importing Core here would open the old configuration and database.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'preferences'"
        ).fetchone():
            return []
        rows = db.execute(
            "SELECT key, value FROM preferences "
            "WHERE scope='global' AND scope_id='global' AND key IN (?, ?)",
            (TMS_ACCOUNT_SNAPSHOT_KEY, TMS_PENDING_REMOVAL),
        )
        refs = []
        for name, raw in rows:
            value = json.loads(raw).get("val")
            if name == TMS_ACCOUNT_SNAPSHOT_KEY and isinstance(value, dict):
                refs.append(value.get("_credential"))
            elif name == TMS_PENDING_REMOVAL and isinstance(value, list):
                refs.extend(value)
    return [
        key
        for key in refs
        if isinstance(key, str) and re.fullmatch("[a-f0-9]{64}-[a-f0-9]{64}", key)
    ]


def clear_managed_credentials(data: Path) -> None:
    """Clear only credentials referenced by the stopped installation before deletion."""
    if data.is_symlink() or data.is_junction():
        return
    database = data / "data_v4.db"
    if database.is_file() and not database.is_symlink():
        for key in _session_keys(database):
            delete_credential(TMS_SERVICE + key, TMS_ACCOUNT)
    config = data / "config" / f"{KUNYUN_PLUGIN}_config.json"
    if config.is_file() and config.resolve().is_relative_to(data.resolve()):
        ref = json.loads(config.read_text(encoding="utf-8-sig")).get("kunyun_ref")
        if isinstance(ref, str) and re.fullmatch("[a-f0-9]{32}", ref):
            delete_credential(KUNYUN_SERVICE + ref, KUNYUN_PLUGIN)
