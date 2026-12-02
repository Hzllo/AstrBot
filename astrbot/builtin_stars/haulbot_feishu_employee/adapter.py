"""Employee account transport using the host's ordinary message pipeline."""

import asyncio
import hashlib
import json
import math
import os
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from astrbot.api.message_components import At, File, Image, Plain, Reply
from astrbot.api.platform import (
    AstrBotMessage,
    AstrMessageEvent,
    MessageMember,
    MessageSession,
    MessageType,
    Platform,
    PlatformMetadata,
)
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.register import platform_cls_map, register_platform_adapter
from astrbot.core.platform.sources.lark.app_registration import (
    DEFAULT_FEISHU_OPEN_DOMAIN,
    LarkAppRegistration,
    poll_app_registration_once,
    request_app_registration,
)
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .worker_client import WorkerClient, WorkerError

TYPE = "feishu_employee"
DEFAULT_CONFIG = {
    "type": TYPE,
    "id": TYPE,
    "enable": False,
    "allowed_chat_ids": [],
    "allow_all_chats": False,
}
SCHEMA = {
    "allowed_chat_ids": {
        "type": "list",
        "description": "允许处理的聊天 ID",
        "hint": "填写飞书 chat_id；默认不处理任何会话。",
    },
    "allow_all_chats": {
        "type": "bool",
        "description": "处理所有有权访问的聊天",
        "hint": "开启后自动处理自然私聊和群内真实 @员工。请明确确认范围。",
    },
}


def message_text(content: str, message_type: str) -> str:
    """Project Feishu text and post bodies without discarding link destinations."""
    body = json.loads(content or "{}")
    if not isinstance(body, dict):
        raise ValueError("Invalid Feishu message body.")
    if message_type != "post" or isinstance(body.get("text"), str):
        return str(body.get("text", ""))
    post = body if "content" in body else next(iter(body.values()), {})
    if not isinstance(post, dict) or not isinstance(post.get("content", []), list):
        raise ValueError("Invalid Feishu post body.")
    paragraphs = [str(post.get("title", ""))]
    for row in post.get("content", []):
        if not isinstance(row, list):
            continue
        parts = []
        for item in row:
            if not isinstance(item, dict):
                continue
            text, href = str(item.get("text", "")), str(item.get("href", ""))
            parts.append(
                f"{text} ({href})" if href and text and href != text else text or href
            )
        paragraphs.append("".join(parts))
    return "\n".join(paragraphs).strip()


def safe_status(value: dict) -> dict:
    """Expose account and authorization state, never CLI credential objects.

    Args:
        value: Internal employee state and optional public QR information.

    Returns:
        Whitelisted fields with only valid Feishu verification URLs.
    """
    account = value.get("account")
    authorization = value.get("authorization")
    safe_authorization = None
    if isinstance(authorization, dict):
        url = str(authorization.get("verification_url") or "")
        try:
            parsed = urlsplit(url)
            valid_url = (
                parsed.scheme == "https"
                and parsed.hostname in {"accounts.feishu.cn", "open.feishu.cn"}
                and not parsed.username
                and not parsed.password
                and parsed.port in {None, 443}
                and not parsed.fragment
            )
        except ValueError:
            valid_url = False
        expires = authorization.get("expires_in")
        if (
            valid_url
            and authorization.get("stage") in {"application", "employee"}
            and isinstance(expires, int)
            and not isinstance(expires, bool)
            and 0 < expires <= 3600
        ):
            safe_authorization = {
                "stage": authorization["stage"],
                "verification_url": url,
                "user_code": str(authorization.get("user_code") or "")[:256],
                "expires_in": expires,
            }
    return {
        "status": str(value.get("status", "unauthorized")),
        "app_ready": value.get("app_ready") is True,
        "account": {
            key: str(account.get(key, "")) for key in ("open_id", "tenant_key", "name")
        }
        if isinstance(account, dict)
        else None,
        "scope": [str(item) for item in value.get("scope", [])]
        if isinstance(value.get("scope"), list)
        else [],
        "missing_scopes": [
            item for item in value.get("missing_scopes", []) if isinstance(item, str)
        ]
        if isinstance(value.get("missing_scopes"), list)
        else [],
        "last_error": str(value.get("last_error") or "")[:500],
        "authorization": safe_authorization,
    }


def register_adapter() -> None:
    if TYPE not in platform_cls_map:
        register_platform_adapter(
            TYPE,
            "Feishu employee account",
            DEFAULT_CONFIG.copy(),
            adapter_display_name="飞书数字员工（员工账号）",
            config_metadata=SCHEMA,
            support_streaming_message=True,
        )(FeishuEmployeeAdapter)


class EmployeeMessageEvent(AstrMessageEvent):
    def __init__(self, message, adapter, target):
        super().__init__(
            message.message_str, message, adapter.meta(), message.session_id
        )
        self.adapter = adapter
        self.target = target
        self._output_index = 0
        self._delivery_error: Exception | None = None

    async def send(self, message: MessageChain) -> None:
        if message is None:
            return
        try:
            await self.adapter.send_chain(message, self.target, self)
        except Exception as exc:
            self._delivery_error = exc
            raise
        await super().send(message)

    async def send_streaming(self, generator, use_fallback=False) -> None:
        # Employee accounts use ordinary messages, buffering model text into one reply.
        chain = MessageChain([])
        async for part in generator:
            if part.type in {"reasoning", "tool_call", "agent_stats", "break"}:
                continue
            chain.chain.extend(part.chain)
        chain.squash_plain()
        if chain.chain:
            await self.send(chain)


class FeishuEmployeeAdapter(Platform):
    def __init__(self, platform_config, platform_settings, event_queue):
        super().__init__(platform_config, event_queue)
        allowed = platform_config.get("allowed_chat_ids", [])
        if not isinstance(allowed, list) or any(
            not isinstance(item, str) for item in allowed
        ):
            raise ValueError("Allowed chat IDs must be a list of strings.")
        self.allowed_chats = {item.strip() for item in allowed if item.strip()}
        self.allow_all = platform_config.get("allow_all_chats") is True
        instance = hashlib.sha256(str(platform_config["id"]).encode()).hexdigest()[:32]
        self.data_dir = (
            Path(get_astrbot_plugin_data_path()) / "haulbot_feishu_employee" / instance
        )
        self.profile = f"haulbot-{instance}"
        self.employee_status = safe_status({})
        self.worker: WorkerClient | None = None
        self._inbound_tasks: set[asyncio.Task] = set()
        self._ready = asyncio.Event()
        self._authorization_lock = asyncio.Lock()
        self._authorization: dict | None = None
        self._authorization_deadline = 0.0
        self._registration: LarkAppRegistration | None = None
        self._registration_poll_at = 0.0
        self._registration_interval = 0
        self._pending_app: dict | None = None
        self._closed = False

    def meta(self):
        return PlatformMetadata(
            TYPE,
            "Feishu employee account",
            str(self.config["id"]),
            adapter_display_name="飞书数字员工（员工账号）",
            support_streaming_message=True,
        )

    async def run(self):
        root = Path(__file__).resolve().parent
        suffix = ".exe" if os.name == "nt" else ""
        node, cli = (
            root / "runtime" / f"node{suffix}",
            root / "runtime" / f"lark-cli{suffix}",
        )
        if not node.is_file() or not cli.is_file():
            raise WorkerError(
                "Bundled Feishu runtime is missing. Install a complete HaulBot package."
            )
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.worker = WorkerClient(self._notification)
        try:
            await self.worker.open(node, root / "worker" / "main.mjs")
            result = await self.worker.request(
                "configure",
                {
                    "cli_path": str(cli),
                    "data_dir": str(self.data_dir.resolve()),
                    "profile": self.profile,
                    "allowed_chat_ids": sorted(self.allowed_chats),
                    "allow_all_chats": self.allow_all,
                    "poll_interval_ms": 30000,
                },
            )
            self.employee_status = safe_status(result)
            self._ready.set()
            try:
                await self.auth_status()
            except WorkerError as exc:
                self.employee_status = safe_status(
                    {**self.employee_status, "status": "error", "last_error": str(exc)}
                )
            await self.worker.wait()
        finally:
            self._ready.set()
            await self.terminate()

    def _notification(self, event, data):
        if self._closed:
            return
        if event == "status" and isinstance(data, dict):
            self.employee_status = safe_status(data)
        elif event == "inbound" and isinstance(data, dict):
            task = asyncio.create_task(self.handle_inbound(data))
            self._inbound_tasks.add(task)
            task.add_done_callback(self._inbound_tasks.discard)

    def _authorization_status(self):
        """Return the public QR step with its remaining lifetime.

        Returns:
            Whitelisted employee state and the active public verification URL.
        """
        authorization = self._authorization
        if authorization:
            authorization = {
                **authorization,
                "expires_in": math.ceil(
                    self._authorization_deadline - time.monotonic()
                ),
            }
        return safe_status({**self.employee_status, "authorization": authorization})

    async def auth_status(self):
        """Advance the active QR step and report the employee connection.

        Returns:
            Safe connection state, including the current QR step if pending.

        Raises:
            WorkerError: The instance is closed or its worker is unavailable.
        """
        await asyncio.wait_for(self._ready.wait(), 10)
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        begin_employee_auth = False
        async with self._authorization_lock:
            if self._closed:
                raise WorkerError("Feishu employee connection was closed.")
            if self._pending_app and self.employee_status["status"] == "error":
                return self._authorization_status()
            if self._registration:
                now = time.monotonic()
                if now >= self._authorization_deadline:
                    self._registration = None
                    self._authorization = None
                    self.employee_status.update(
                        status="unauthorized",
                        last_error="The QR code expired. Scan a new code to connect.",
                    )
                    return self._authorization_status()
                if now < self._registration_poll_at:
                    return self._authorization_status()
                self._registration_poll_at = now + self._registration_interval
                try:
                    result = await poll_app_registration_once(
                        domain=DEFAULT_FEISHU_OPEN_DOMAIN,
                        device_code=self._registration.device_code,
                    )
                except Exception:
                    self.employee_status["last_error"] = (
                        "Unable to check the QR code. Retrying while the code is valid."
                    )
                    return self._authorization_status()
                if self._closed:
                    raise WorkerError("Feishu employee connection was closed.")
                status = result.get("status")
                if status in {"pending", "slow_down"}:
                    if status == "slow_down":
                        self._registration_interval = min(
                            self._registration_interval + 5, 60
                        )
                        self._registration_poll_at = (
                            time.monotonic() + self._registration_interval
                        )
                    self.employee_status["last_error"] = ""
                    return self._authorization_status()
                self._registration = None
                self._authorization = None
                if status != "created":
                    self.employee_status.update(
                        status="unauthorized",
                        last_error={
                            "denied": "QR connection was cancelled. Scan again to retry.",
                            "expired": "The QR code expired. Scan a new code to connect.",
                        }.get(status, "QR connection failed. Scan again to retry."),
                    )
                    return self._authorization_status()
                if (
                    result.get("tenant_brand") not in {None, "", "feishu"}
                    or not isinstance(result.get("app_id"), str)
                    or not result["app_id"].strip()
                    or not isinstance(result.get("app_secret"), str)
                    or not result["app_secret"].strip()
                ):
                    self.employee_status.update(
                        status="error",
                        last_error="Feishu did not return usable application credentials.",
                    )
                    return self._authorization_status()
                self._pending_app = {
                    "app_id": result["app_id"],
                    "app_secret": result["app_secret"],
                }
                self.worker.secrets = (*self.worker.secrets, result["app_secret"])
            if self._pending_app:
                try:
                    self.employee_status = safe_status(
                        await self.worker.request("app.configure", self._pending_app)
                    )
                except WorkerError:
                    try:
                        self.employee_status = safe_status(
                            await self.worker.request("auth.status")
                        )
                    except WorkerError:
                        pass
                if not self.employee_status["app_ready"]:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to finish the connection. Retry to continue.",
                    )
                    return self._authorization_status()
                self._pending_app = None
                begin_employee_auth = True
            else:
                worker_status = safe_status(await self.worker.request("auth.status"))
                if (
                    not worker_status["app_ready"]
                    and not self.employee_status["app_ready"]
                    and self.employee_status["status"] in {"unauthorized", "error"}
                    and self.employee_status["last_error"]
                ):
                    worker_status.update(
                        status=self.employee_status["status"],
                        last_error=self.employee_status["last_error"],
                    )
                self.employee_status = worker_status
                status = self.employee_status["status"]
                if status != "authorizing":
                    self._authorization = None
                elif time.monotonic() >= self._authorization_deadline:
                    self._authorization = None
                    self.employee_status.update(
                        status="unauthorized",
                        last_error="The QR code expired. Scan a new code to connect.",
                    )
                if status == "authorized" and (self.allow_all or self.allowed_chats):
                    self.employee_status = safe_status(
                        await self.worker.request("start", timeout=180)
                    )
            result = self._authorization_status()
        if begin_employee_auth:
            return await self.auth_start()
        return result

    async def auth_start(self):
        """Start or reuse QR onboarding for this installation's employee.

        Returns:
            Safe connection state and a public QR code, or a safe error state.

        Raises:
            WorkerError: The instance is closed or its worker is unavailable.
        """
        await asyncio.wait_for(self._ready.wait(), 10)
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        async with self._authorization_lock:
            if self._closed:
                raise WorkerError("Feishu employee connection was closed.")
            now = time.monotonic()
            if self._registration and now < self._authorization_deadline:
                return self._authorization_status()
            self.employee_status = safe_status(await self.worker.request("auth.status"))
            if (
                self._authorization
                and now < self._authorization_deadline
                and self.employee_status["status"] == "authorizing"
            ):
                return self._authorization_status()
            self._registration = None
            self._authorization = None
            if not self.employee_status["app_ready"] and not self._pending_app:
                try:
                    registration = await request_app_registration(
                        DEFAULT_FEISHU_OPEN_DOMAIN
                    )
                    if self._closed:
                        raise WorkerError("Feishu employee connection was closed.")
                    authorization = safe_status(
                        {
                            "authorization": {
                                "stage": "application",
                                "verification_url": registration.verification_uri_complete
                                or registration.verification_uri,
                                "user_code": registration.user_code,
                                "expires_in": registration.expires_in,
                            }
                        }
                    )["authorization"]
                    if (
                        not authorization
                        or not isinstance(registration.device_code, str)
                        or not registration.device_code
                        or not isinstance(registration.interval, int)
                        or isinstance(registration.interval, bool)
                        or not 1 <= registration.interval <= 60
                        or registration.device_code
                        in unquote(authorization["verification_url"])
                        or registration.device_code in authorization["user_code"]
                    ):
                        raise WorkerError("Feishu returned an invalid QR registration.")
                except Exception:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to obtain a QR code. Retry to connect.",
                    )
                    return self._authorization_status()
                self._registration = registration
                self._authorization = authorization
                self._authorization_deadline = (
                    time.monotonic() + registration.expires_in
                )
                self._registration_interval = registration.interval
                self._registration_poll_at = (
                    time.monotonic() + self._registration_interval
                )
                self.employee_status.update(status="authorizing", last_error="")
                return self._authorization_status()
            if not self._pending_app:
                if self.employee_status["status"] == "running":
                    self.employee_status = safe_status(
                        await self.worker.request("stop")
                    )
                    for task in tuple(self._inbound_tasks):
                        task.cancel()
                    await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
                try:
                    result = await self.worker.request("auth.start")
                    if self._closed:
                        raise WorkerError("Feishu employee connection was closed.")
                    authorization = safe_status(
                        {
                            "authorization": {**result, "stage": "employee"},
                        }
                    )["authorization"]
                    if not authorization:
                        raise WorkerError(
                            "Feishu returned an invalid employee QR code."
                        )
                except WorkerError:
                    self.employee_status.update(
                        status="error",
                        last_error="Unable to obtain the employee QR code. Retry to continue.",
                    )
                    return self._authorization_status()
                self._authorization = authorization
                self._authorization_deadline = (
                    time.monotonic() + authorization["expires_in"]
                )
                self.employee_status.update(status="authorizing", last_error="")
                return self._authorization_status()
        return await self.auth_status()

    def _check_target(self, chat_id):
        if not chat_id or not (self.allow_all or chat_id in self.allowed_chats):
            raise ValueError("Chat is outside this employee instance's allowed scope.")

    def create_inbound_event(self, data):
        account = self.employee_status.get("account") or {}
        if (
            not account.get("open_id")
            or not account.get("tenant_key")
            or data.get("self_id") != account["open_id"]
            or data.get("tenant_key") != account["tenant_key"]
        ):
            raise ValueError("Feishu account or tenant does not match this instance.")
        self._check_target(data.get("chat_id"))
        if (
            not data.get("message_id")
            or not data.get("sender_id")
            or data["sender_id"] == account["open_id"]
            or data.get("chat_type") not in {"p2p", "group"}
        ):
            raise ValueError("Invalid Feishu inbound identity or message.")
        text = message_text(data.get("content", ""), data.get("message_type", "text"))
        mentions = data.get("mentions") or []
        components = [
            At(qq=str(item["id"]), name=str(item.get("name", "")))
            for item in mentions
            if isinstance(item, dict) and item.get("id")
        ]
        for index, item in enumerate(mentions, 1):
            if isinstance(item, dict):
                text = text.replace(str(item.get("key") or f"@_user_{index}"), "")
        components.append(Plain(text.strip()))
        reply = data.get("reply")
        if (
            isinstance(reply, dict)
            and reply.get("message_id")
            and reply.get("sender_id")
            and reply.get("message_id") == data.get("parent_id")
        ):
            quoted = message_text(
                reply.get("content", ""), reply.get("message_type", "text")
            )
            components.append(
                Reply(
                    id=str(reply["message_id"]),
                    sender_id=str(reply["sender_id"]),
                    sender_nickname=str(reply.get("sender_name", "")),
                    message_str=quoted,
                    chain=[Plain(quoted)] if quoted else [],
                )
            )
        paths = []
        for attachment in data.get("attachments") or []:
            path = Path(str(attachment.get("path", "")))
            resolved = path.resolve(strict=True)
            if (
                not path.is_absolute()
                or path.is_symlink()
                or not resolved.is_relative_to(self.data_dir.resolve())
                or not resolved.is_file()
                or not 0 < resolved.stat().st_size <= 50 * 1024 * 1024
            ):
                raise ValueError("Invalid Feishu attachment path or size.")
            kind = attachment.get("type")
            if kind not in {"image", "file"}:
                raise ValueError("Unsupported Feishu attachment type.")
            components.append(
                Image.fromFileSystem(str(resolved))
                if kind == "image"
                else File(
                    name=Path(str(attachment.get("name") or resolved.name)).name,
                    file=str(resolved),
                )
            )
            paths.append(str(resolved))
        message = AstrBotMessage()
        message.type = (
            MessageType.GROUP_MESSAGE
            if data["chat_type"] == "group"
            else MessageType.FRIEND_MESSAGE
        )
        message.self_id = account["open_id"]
        message.sender = MessageMember(
            data["sender_id"], str(data.get("sender_name", ""))
        )
        message.group_id = data["chat_id"] if data["chat_type"] == "group" else ""
        message.message_id = str(data["message_id"])
        message.message, message.message_str, message.raw_message = (
            components,
            text.strip(),
            data,
        )
        thread = str(data.get("thread_id") or "")
        message.session_id = "/".join(
            quote(str(value), safe="")
            for value in (
                account["tenant_key"],
                account["open_id"],
                data["chat_id"],
                thread,
            )
        )
        if data.get("create_time"):
            message.timestamp = int(float(data["create_time"]) / 1000)
        target = {
            "chat_id": data["chat_id"],
            "thread_id": thread,
            "reply_to": message.message_id,
            "inbound_id": message.message_id,
        }
        event = EmployeeMessageEvent(message, self, target)
        event.set_extra("_session_resolved", True)
        event.set_extra("feishu_parent_id", str(data.get("parent_id") or ""))
        event.set_extra("feishu_root_id", str(data.get("root_id") or ""))
        for path in paths:
            event.track_temporary_local_file(path)
        return event

    async def handle_inbound(self, data):
        outcome, error = "completed", ""
        try:
            event = self.create_inbound_event(data)
            receipt = event.request_processing_receipt()
            self.commit_event(event)
            await receipt
            if event._delivery_error is not None:
                outcome, error = (
                    "failed",
                    "Host could not deliver this Feishu response.",
                )
        except asyncio.CancelledError:
            outcome = "cancelled"
        except Exception:
            outcome, error = "failed", "Host could not process this Feishu message."
        if self.worker is not None:
            try:
                params = {
                    "message_id": str(data.get("message_id", "")),
                    "outcome": outcome,
                }
                if error:
                    params["error"] = error
                await self.worker.request("complete", params, timeout=5)
            except (WorkerError, OSError):
                pass

    async def send_chain(self, chain, target, event=None):
        self._check_target(target.get("chat_id"))
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable.")
        parts = []
        text = "".join(part.text for part in chain.chain if isinstance(part, Plain))
        if text.strip():
            parts.append({"kind": "text", "text": text})
        for part in chain.chain:
            if isinstance(part, Image):
                parts.append(
                    {
                        "kind": "image",
                        "path": str(
                            Path(await part.convert_to_file_path()).resolve(strict=True)
                        ),
                    }
                )
            elif isinstance(part, File):
                parts.append(
                    {
                        "kind": "file",
                        "path": str(Path(await part.get_file()).resolve(strict=True)),
                    }
                )
            elif not isinstance(part, (Plain, At, Reply)):
                raise ValueError(
                    "This Feishu employee channel supports text, images and files."
                )
        requests = []
        for part in parts:
            index = event._output_index if event else 0
            if event:
                event._output_index += 1
            identity = json.dumps([self.meta().id, target, index, part], sort_keys=True)
            key = (
                hashlib.sha256(identity.encode()).hexdigest()[:50]
                if target.get("inbound_id")
                else uuid4().hex
            )
            requests.append(
                self.worker.request("send", {**target, **part, "idempotency_key": key})
            )
        # Hand off every part before reporting a delivery failure; the worker owns retries.
        results = await asyncio.gather(*requests, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
            if result.get("identity") != "user" or not result.get("message_id"):
                raise WorkerError("Feishu did not confirm employee message delivery.")

    async def send_by_session(
        self, session: MessageSession, message_chain: MessageChain
    ):
        values = [unquote(value) for value in session.session_id.split("/")]
        account = self.employee_status.get("account") or {}
        if len(values) != 4 or values[:2] != [
            account.get("tenant_key"),
            account.get("open_id"),
        ]:
            raise ValueError("Feishu session belongs to another employee or tenant.")
        await self.send_chain(
            message_chain,
            {"chat_id": values[2], "thread_id": values[3]},
        )
        await super().send_by_session(session, message_chain)

    async def terminate(self):
        if self._closed:
            return
        self._closed = True
        self._registration = None
        self._pending_app = None
        self._authorization = None
        for task in tuple(self._inbound_tasks):
            task.cancel()
        await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
        if self.worker:
            await self.worker.close()
            self.worker.secrets = ()
