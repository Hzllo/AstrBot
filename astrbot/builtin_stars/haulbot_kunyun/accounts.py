"""One plugin configuration, protected by the system credential store."""

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable
from uuid import uuid4

from astrbot.core.utils.plugin_kv_store import PluginKVStoreMixin

from .catalog import QueryError, invalid
from .client import Client, Session, http_client

PLUGIN = "haulbot_kunyun"
KEY = "binding"


def _vault(service: str, operation: str, secret: str = "") -> str | None:
    """Use native stores only. A plaintext keyring fallback is not acceptable."""
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring as Keyring
        else:
            from keyring.backends.SecretService import Keyring

        backend = Keyring()
        if operation == "save":
            backend.set_password(service, PLUGIN, secret)
            if backend.get_password(service, PLUGIN) != secret:
                raise ValueError
        elif operation == "load":
            return backend.get_password(service, PLUGIN)
        elif operation == "delete":
            if backend.get_password(service, PLUGIN) is not None:
                backend.delete_password(service, PLUGIN)
                if backend.get_password(service, PLUGIN) is not None:
                    raise ValueError
        else:
            raise ValueError
    except Exception:
        raise QueryError("vault", "系统凭据库不可用，请检查系统授权后重试。") from None
    return None


def _credentials(account: object, password: object) -> tuple[str, str]:
    if not (
        isinstance(account, str)
        and 0 < len(account.strip()) <= 128
        and account.isprintable()
        and isinstance(password, str)
        and password.strip()
        and len(password) <= 512
    ):
        raise invalid("请同时填写鲲运账号和密码。")
    return account.strip(), password


def _mask(name: str) -> str:
    return name[:1] + "***" + (name[-2:] if len(name) > 4 else "")


def stale() -> QueryError:
    return QueryError("stale", "账号配置已变化，请重新打开鲲运设置。")


class Binding:
    def __init__(self, saved: dict) -> None:
        self.saved = saved
        self.revision = uuid4().hex
        self.session = Session()
        self.revoked = False
        self.jobs: set[asyncio.Task] = set()

    @property
    def service(self) -> str:
        return "HaulBot/Kunyun/" + self.saved["ref"]

    def check(self) -> None:
        if self.revoked:
            raise stale()

    def status(self) -> dict:
        self.check()
        return {
            "revision": self.revision,
            "account": self.saved.get("mask", ""),
            "removePending": bool(self.saved.get("removePending")),
            "blocked": self.session.blocked,
        }

    async def credentials(self) -> tuple[str, str]:
        self.check()
        secret = await asyncio.to_thread(_vault, self.service, "load")
        self.check()
        try:
            account = json.loads(secret) if secret else {}
            return _credentials(account["account"], account["password"])
        except (ValueError, KeyError, TypeError, QueryError):
            raise QueryError("vault", "请在本机重新配置鲲运账号。") from None

    def revoke(self) -> None:
        self.revoked = True
        self.session.reset()
        for job in self.jobs:
            job.cancel()


class Accounts:
    """Only a non-secret reference and an account mask go into preferences."""

    def __init__(self, store: PluginKVStoreMixin) -> None:
        self.store = store
        self.lock = asyncio.Lock()
        self.binding: Binding | None = None
        self.closed = False

    async def _get(self) -> Binding:
        if self.closed:
            raise stale()
        if not self.binding or self.binding.revoked:
            saved = await self.store.get_kv_data(KEY, {})
            if not isinstance(saved, dict):
                raise QueryError("vault", "鲲运配置不可用。")
            if saved:
                ref, mask = saved.get("ref"), saved.get("mask")
                pending = (
                    set(saved) == {"ref", "removePending"}
                    and saved["removePending"] is True
                )
                bound = (
                    set(saved) == {"ref", "mask"}
                    and isinstance(mask, str)
                    and re.fullmatch(r".\*{3}(?:..)?", mask)
                )
                if not (
                    isinstance(ref, str)
                    and re.fullmatch("[0-9a-f]{32}", ref)
                    and (pending or bound)
                ):
                    raise QueryError("vault", "鲲运配置不可用。")
            self.binding = Binding(saved)
        return self.binding

    async def status(self) -> dict:
        async with self.lock:
            return (await self._get()).status()

    async def _erase(self, binding: Binding) -> None:
        """Revoke persistently before touching the keychain, even if it is locked."""
        binding.revoke()
        if not binding.saved:
            return
        await self.store.put_kv_data(
            KEY,
            {"ref": binding.saved["ref"], "removePending": True},
        )
        await asyncio.to_thread(_vault, binding.service, "delete")
        await self.store.delete_kv_data(KEY)

    async def configure(self, body: dict, *, clear: bool) -> dict:
        if set(body) != (
            {"revision"} if clear else {"revision", "account", "password"}
        ):
            raise invalid()
        credentials = None if clear else _credentials(body["account"], body["password"])
        async with self.lock:
            old = await self._get()
            if body["revision"] != old.revision:
                raise stale()
            await self._erase(old)
            if credentials is None:
                return (await self._get()).status()
            username, password = credentials
            ref = uuid4().hex
            new = Binding({"ref": ref, "mask": _mask(username)})
            async with http_client() as http:
                await new.session.login(http, new.check, username, password)
            new.check()
            # A crash during save must not leave a usable half-written binding.
            await self.store.put_kv_data(KEY, {"ref": ref, "removePending": True})
            secret = json.dumps(
                {"account": username, "password": password}, ensure_ascii=False
            )
            await asyncio.to_thread(_vault, new.service, "save", secret)
            new.check()
            await self.store.put_kv_data(KEY, new.saved)
            self.binding = new
            return new.status()

    async def run(self, query: Callable[[Client], Awaitable[dict]]) -> dict:
        async with self.lock:
            binding = await self._get()
            if not binding.saved or binding.saved.get("removePending"):
                raise QueryError(
                    "unconfigured",
                    "请在 HaulBot 的「鲲运 → 账号配置」中完成验证，请勿在聊天中发送凭据。",
                )

        async def execute() -> dict:
            async with http_client() as http:
                client = Client(
                    binding.session, http, binding.credentials, binding.check
                )
                await client.authenticate()
                return await query(client)

        task = asyncio.create_task(execute(), name="kunyun:read")
        binding.jobs.add(task)
        try:
            result = await task
            binding.check()
            return result
        except asyncio.CancelledError:
            if binding.revoked:
                raise stale() from None
            raise
        finally:
            binding.jobs.discard(task)

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
            if self.binding:
                self.binding.revoke()
                await asyncio.gather(*self.binding.jobs, return_exceptions=True)
                self.binding = None
