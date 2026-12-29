"""One plugin configuration, protected by the system credential store."""

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable
from uuid import uuid4

from astrbot.api import AstrBotConfig

from .catalog import QueryError, invalid
from .client import Client, Session, http_client

PLUGIN = "haulbot_kunyun"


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
    return QueryError(
        "stale", "配置已变化，请重新打开「外部系统连接器」的「插件配置」。"
    )


class ConnectorConfig(AstrBotConfig):
    """Keep the native plugin form and store only a mask and a vault reference."""

    def save_config(
        self, replace_config: dict | None = None, *, indent: int = 2
    ) -> None:
        if replace_config is None:
            super().save_config(indent=indent)
            return
        try:
            self._save_credentials(replace_config)
        except QueryError as exc:
            raise ValueError(str(exc)) from None

    def _save_credentials(self, form: dict) -> None:
        if (
            set(form) - self.keys()
            or not {"kunyun_account", "kunyun_password"} <= form.keys()
        ):
            raise invalid("请同时填写鲲运账号和密码。")
        ref = self["kunyun_ref"]
        if form.get("kunyun_ref", "") != ref:
            raise stale()
        account, password = form["kunyun_account"], form["kunyun_password"]
        if account and account == self["kunyun_account"]:
            if password:
                raise invalid("更换凭据时，请填写完整的鲲运账号和密码。")
            return
        credentials = (
            None if account == password == "" else _credentials(account, password)
        )
        if ref:
            if not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{32}", ref):
                raise invalid("鲲运配置不可用。")
            # A locked vault must never reactivate a revoked account on restart.
            super().save_config({"kunyun_account": "", "kunyun_password": ""})
            _vault("HaulBot/Kunyun/" + ref, "delete")
        if credentials is None:
            super().save_config({"kunyun_ref": ""})
            return
        username, password = credentials
        ref = uuid4().hex
        super().save_config({"kunyun_ref": ref})
        secret = json.dumps(
            {"account": username, "password": password}, ensure_ascii=False
        )
        _vault("HaulBot/Kunyun/" + ref, "save", secret)
        super().save_config({"kunyun_account": _mask(username)})


class Accounts:
    """One session per plugin load. Authenticate on the first operation."""

    def __init__(self, config: ConnectorConfig) -> None:
        self.config = config
        self.ref = config["kunyun_ref"]
        self.session = Session()
        self.closed = False
        self.jobs: set[asyncio.Task] = set()

    def check(self) -> None:
        if self.closed or self.ref != self.config["kunyun_ref"]:
            raise stale()
        mask = self.config["kunyun_account"]
        if not mask:
            raise QueryError(
                "unconfigured",
                "请在「技能中心 → 插件 → 外部系统连接器 → 插件配置」中填写鲲运账号和密码，请勿在聊天中发送凭据。",
            )
        if not (
            isinstance(self.ref, str)
            and re.fullmatch("[0-9a-f]{32}", self.ref)
            and isinstance(mask, str)
            and re.fullmatch(r".\*{3}(?:..)?", mask)
        ):
            raise QueryError("vault", "鲲运配置不可用。")

    async def credentials(self) -> tuple[str, str]:
        self.check()
        secret = await asyncio.to_thread(_vault, "HaulBot/Kunyun/" + self.ref, "load")
        self.check()
        try:
            account = json.loads(secret) if secret else {}
            credentials = _credentials(account["account"], account["password"])
            if _mask(credentials[0]) != self.config["kunyun_account"]:
                raise ValueError
            return credentials
        except (ValueError, KeyError, TypeError, QueryError):
            raise QueryError(
                "vault",
                "请在「外部系统连接器」的「插件配置」中重新填写鲲运账号和密码。",
            ) from None

    async def run(self, operation: Callable[[Client], Awaitable[dict]]) -> dict:
        self.check()
        client = Client(self.session, http_client(), self.credentials, self.check)

        async def execute() -> dict:
            async with client.http:
                await client.authenticate()
                generation = self.session.generation
                try:
                    return await operation(client)
                except QueryError as exc:
                    if exc.code == "expired":
                        self.session.expire(generation)
                    raise

        task = asyncio.create_task(execute(), name="kunyun:request")
        self.jobs.add(task)
        try:
            result = await task
            self.check()
            return result
        except asyncio.CancelledError:
            if self.closed:
                if client.write_started:
                    return {"state": "unknown"}
                raise stale() from None
            raise
        except QueryError:
            if client.write_started:
                return {"state": "unknown"}
            raise
        finally:
            self.jobs.discard(task)

    async def close(self) -> None:
        self.closed = True
        self.session.reset()
        for job in self.jobs:
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
