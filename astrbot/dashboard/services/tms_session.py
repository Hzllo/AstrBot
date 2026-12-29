"""Private TMS login state. Only the session credential lives in the OS vault."""

import asyncio
import datetime
import time
from dataclasses import dataclass, field

from astrbot import logger
from astrbot.utils.managed_credentials import (
    TMS_ACCOUNT,
    TMS_SERVICE,
    delete_credential,
    native_vault,
)


def credential(key: str, operation: str, secret: str = "") -> str | None:
    service = TMS_SERVICE + key
    if operation == "delete":
        delete_credential(service, TMS_ACCOUNT)
        return None
    try:
        vault = native_vault()
        if operation == "save":
            vault.set_password(service, TMS_ACCOUNT, secret)
        elif operation == "load":
            return vault.get_password(service, TMS_ACCOUNT)
    except Exception as exc:
        logger.warning(
            "TMS credential %s unavailable (%s)", operation, type(exc).__name__
        )
    return None


def session_expiry(body: dict) -> int:
    millis = body.get("sessionExpiresAt")
    if type(millis) is not int or not time.time() < millis // 1000 < 253402300800:
        raise ValueError("Invalid TMS session deadline")
    return millis // 1000


@dataclass(repr=False)
class TmsSession:
    sid: str
    user: dict
    key: str
    secret: str
    expires: int
    access_token: str = ""
    access_deadline: float = 0
    pending: dict[str, asyncio.Task[dict]] = field(default_factory=dict)
    expiry_task: asyncio.Task | None = None

    def snapshot(self) -> dict:
        self.user["expires_at"] = datetime.datetime.fromtimestamp(
            self.expires, datetime.UTC
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {**self.user, "_credential": self.key}

    def stop(self) -> None:
        for task in (*self.pending.values(), self.expiry_task):
            if task and task is not asyncio.current_task():
                task.cancel()
        self.access_token = self.secret = ""
