"""Private TMS login state. Only the session credential lives in the OS vault."""

import asyncio
import datetime
import sys
import time
from dataclasses import dataclass, field

from astrbot import logger


def credential(key: str, operation: str, secret: str = "") -> str | None:
    # Select only native backends. Third-party keyring plugins may store plaintext.
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring as Keyring
        else:
            from keyring.backends.SecretService import Keyring
        vault = Keyring()
        service = f"HaulBot/{key}"
        if operation == "save":
            vault.set_password(service, "session", secret)
        elif operation == "load":
            return vault.get_password(service, "session")
        elif operation == "delete":
            vault.delete_password(service, "session")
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
