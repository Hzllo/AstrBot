"""Desktop data ownership. The reset entry point runs before Core opens its DB."""

import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path

from astrbot.utils.managed_credentials import clear_managed_credentials

OWNER_FILE = "account-owner.json"


def managed_root() -> Path | None:
    """Only the installed Desktop's default home belongs to its reset lifecycle."""
    if (
        os.environ.get("ASTRBOT_DESKTOP_CLIENT") != "1"
        or os.environ.get("ASTRBOT_DESKTOP_MANAGED") != "1"
    ):
        return None
    root = Path.home() / ".haulbot"
    return root if Path(os.environ.get("ASTRBOT_ROOT", "")) == root else None


def _write(path: Path, record: dict[str, str]) -> None:
    file = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temp = Path(file.name)
    try:
        with file:
            json.dump(record, file)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def reset_local_data() -> None:
    """Reset a stopped Desktop installation once, never a custom or linked root."""
    root = managed_root()
    if root is None:
        raise ValueError("Only the managed HaulBot installation can be reset.")
    data, logs = root / "data", root / "logs"
    if any(p.is_symlink() or p.is_junction() for p in (root, data, logs)):
        raise ValueError("Refusing to reset linked application data.")
    marker = data / OWNER_FILE
    if marker.exists():
        return
    clear_managed_credentials(data)
    for directory in (data, logs):
        if directory.exists():
            shutil.rmtree(directory)
    data.mkdir(parents=True)
    _write(marker, {"id": uuid.uuid4().hex})


def select_local_account(data: Path, owner: str) -> dict[str, str]:
    """Bind fresh data to a verified TMS user, or request native confirmation."""
    marker = data / OWNER_FILE
    switch = data / "account-switch.json"
    record = json.loads(marker.read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("id"), str)
        or not re.fullmatch("[a-f0-9]{32}", record["id"])
        or "owner" in record
        and (
            not isinstance(record["owner"], str)
            or not re.fullmatch("[a-f0-9]{64}", record["owner"])
        )
    ):
        raise ValueError("Invalid local account marker.")
    data_id = record["id"]
    if "owner" not in record:
        _write(marker, {"id": data_id, "owner": owner})
    elif record["owner"] != owner:
        request_id = uuid.uuid4().hex
        _write(switch, {"id": request_id})
        return {"account_switch_id": request_id}
    switch.unlink(missing_ok=True)
    return {"local_data_id": data_id}
