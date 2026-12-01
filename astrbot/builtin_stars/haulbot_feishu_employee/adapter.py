"""Employee account transport using the host's ordinary message pipeline."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import quote, unquote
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
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .worker_client import WorkerClient, WorkerError

TYPE = "feishu_employee"
DEFAULT_CONFIG = {
    "type": TYPE,
    "id": TYPE,
    "enable": False,
    "app_id": "",
    "app_secret": "",
    "allowed_chat_ids": [],
    "allow_all_chats": False,
}
SCHEMA = {
    "app_id": {
        "type": "string",
        "description": "应用 ID",
        "hint": "飞书员工账号实例首次配置后 App ID 固定（包括尚未完成授权的实例）；更换应用须创建新的机器人实例。其他平台按其接入说明配置。",
        "show_key": True,
    },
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
    """Expose account and authorization state, never CLI credential objects."""
    account = value.get("account")
    return {
        "status": str(value.get("status", "unauthorized")),
        "account": {
            key: str(account.get(key, "")) for key in ("open_id", "tenant_key", "name")
        }
        if isinstance(account, dict)
        else None,
        "scope": [str(item) for item in value.get("scope", [])]
        if isinstance(value.get("scope"), list)
        else [],
        "last_error": str(value.get("last_error") or "")[:500],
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
        if (
            not str(platform_config.get("app_id", "")).strip()
            or not str(platform_config.get("app_secret", "")).strip()
        ):
            raise ValueError("Feishu App ID and App Secret are required.")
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
        self.worker = WorkerClient(
            self._notification, secrets=(str(self.config["app_secret"]),)
        )
        try:
            await self.worker.open(node, root / "worker" / "main.mjs")
            result = await self.worker.request(
                "configure",
                {
                    "cli_path": str(cli),
                    "data_dir": str(self.data_dir.resolve()),
                    "app_id": self.config["app_id"],
                    "app_secret": self.config["app_secret"],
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
                    {"status": "error", "last_error": str(exc)}
                )
            await self.worker.wait()
        finally:
            self._ready.set()
            await self.terminate()

    def _notification(self, event, data):
        if event == "status" and isinstance(data, dict):
            self.employee_status = safe_status(data)
        elif event == "inbound" and isinstance(data, dict) and not self._closed:
            task = asyncio.create_task(self.handle_inbound(data))
            self._inbound_tasks.add(task)
            task.add_done_callback(self._inbound_tasks.discard)

    async def auth_status(self):
        await asyncio.wait_for(self._ready.wait(), 10)
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        async with self._authorization_lock:
            self.employee_status = safe_status(await self.worker.request("auth.status"))
            if self.employee_status["status"] == "authorized" and (
                self.allow_all or self.allowed_chats
            ):
                self.employee_status = safe_status(
                    await self.worker.request("start", timeout=180)
                )
            return self.employee_status

    async def auth_start(self):
        await asyncio.wait_for(self._ready.wait(), 10)
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable. Enable or reload the bot.")
        async with self._authorization_lock:
            if self.employee_status["status"] == "running":
                self.employee_status = safe_status(await self.worker.request("stop"))
                for task in tuple(self._inbound_tasks):
                    task.cancel()
                await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
            result = await self.worker.request("auth.start")
        return {
            key: result.get(key, "")
            for key in ("verification_url", "user_code", "expires_in")
        }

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
        for task in tuple(self._inbound_tasks):
            task.cancel()
        await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
        if self.worker:
            await self.worker.close()
