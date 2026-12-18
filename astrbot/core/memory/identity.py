"""The TMS account's remote OpenViking identity issued by the data bootstrap."""

from __future__ import annotations

import datetime
import hashlib
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from astrbot.core import sp

if TYPE_CHECKING:
    from .manager import MemoryManager

MEMORY_IDENTITY_PREF_KEY = "haulbot_memory_identity"
# Display-only flags: refreshed on every login, even when the key version is unchanged.
DISPLAY_FIELDS = ("contributeToTeam", "canWithdrawTeam")
# Changing any of these targets a different remote user, so pending work never follows.
CONNECTION_FIELDS = ("userId", "endpoint", "account", "ovUserId")
_OV_USER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}")


def _text(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def parse_memory_identity(user_id: str, payload: object) -> dict | None:
    """Validate an available bootstrap ``memory`` section.

    Args:
        user_id: TMS user the identity belongs to.
        payload: ``memory`` object with ``available=true``.

    Returns:
        The record to persist, or None when the section breaks the contract.
    """
    if not isinstance(payload, dict) or payload.get("available") is not True:
        return None
    endpoint = _text(payload.get("endpoint")).rstrip("/")
    parsed = urlsplit(endpoint)
    record = {
        "userId": user_id,
        "endpoint": endpoint,
        "account": _text(payload.get("account")),
        "ovUserId": _text(payload.get("userId")),
        "apiKey": _text(payload.get("apiKey")),
        "version": _text(payload.get("version")),
        **{name: payload.get(name) is True for name in DISPLAY_FIELDS},
    }
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not _OV_USER_ID.fullmatch(record["ovUserId"])
        or not all(record[name] for name in ("account", "apiKey", "version"))
    ):
        return None
    return record


def delivery_owner(identity: dict) -> str:
    """Opaque owner of captured turns, so persisted events never hold the endpoint."""
    joined = "\n".join(identity[name] for name in CONNECTION_FIELDS)
    return hashlib.sha256(joined.encode()).hexdigest()


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class MemoryIdentityStore:
    """Persist the identity in shared preferences and wake the memory client.

    Captures recorded for another account or endpoint are discarded by the
    delivery loop, which only submits turns whose owner is the current connection.
    """

    def __init__(self, manager: MemoryManager | None = None) -> None:
        self.manager = manager

    async def saved(self) -> dict | None:
        record = await sp.global_get(MEMORY_IDENTITY_PREF_KEY, None)
        return record if isinstance(record, dict) and record.get("apiKey") else None

    async def apply(self, record: dict) -> None:
        """Store a freshly fetched identity.

        The connection (endpoint, account, user and key) is only replaced when
        a connection field or ``version`` changes; display flags always refresh.

        Args:
            record: Output of :func:`parse_memory_identity`.
        """
        saved = await self.saved()
        same = saved is not None and all(
            saved.get(name) == record[name] for name in (*CONNECTION_FIELDS, "version")
        )
        if same:
            record = {**saved, **{name: record[name] for name in DISPLAY_FIELDS}}
        await sp.global_put(MEMORY_IDENTITY_PREF_KEY, {**record, "fetched_at": _now()})
        self._wake(changed=not same)

    async def clear(self) -> None:
        """Forget the key; used on logout and when no identity is available."""
        await sp.global_remove(MEMORY_IDENTITY_PREF_KEY)
        self._wake(changed=True)

    def _wake(self, *, changed: bool) -> None:
        if self.manager is None:
            return
        # Runs right after the store is written with no await in between, so no
        # cycle can read the new record and still act under the old identity.
        if changed:
            self.manager.invalidate()
        else:
            self.manager.wake()
