"""Employee account transport using the host's ordinary message pipeline."""

import asyncio
import hashlib
import json
from collections import OrderedDict, deque
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote, unquote
from uuid import uuid4

from telegramify_markdown import RenderConfig, convert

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
from astrbot.core.platform.astr_message_event import RETRIEVAL_QUERY_EXTRA
from astrbot.core.platform.astrbot_message import Group
from astrbot.core.platform.register import platform_cls_map, register_platform_adapter

from .connection import EmployeeConnection, bot_route, normalize_bot_config
from .worker_client import WorkerError

TYPE = "feishu_employee"
# Two recent rounds (two lines each) widen retrieval beyond the latest short reply.
RECENT_LINES = 4
RECENT_SESSIONS = 500
# BGE reads only the first 512 tokens: lead with the current line and keep it short.
CURRENT_CHARS = 400
LINE_CHARS = 150
QUERY_CHARS = 500
DEFAULT_CONFIG = {
    "type": TYPE,
    "id": TYPE,
    "enable": False,
    "name": "",
    "group_targets": [],
    "private_targets": [],
}
SCHEMA = {
    "group_targets": {
        "type": "list",
        "description": "回复的群聊",
        "hint": "搜索群名并选择，仅处理这些群里明确提及员工的消息。",
    },
    "private_targets": {
        "type": "list",
        "description": "回复的联系人",
        "hint": "搜索姓名并选择，仅处理与这些联系人的私聊。",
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


def register_adapter(connection: EmployeeConnection) -> None:
    FeishuEmployeeAdapter.shared_account = connection
    if TYPE not in platform_cls_map:
        register_platform_adapter(
            TYPE,
            "Feishu employee account",
            DEFAULT_CONFIG.copy(),
            adapter_display_name="飞书数字员工",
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
        if chain.chain:
            await self.send(chain)


class FeishuEmployeeAdapter(Platform):
    shared_account = None

    @staticmethod
    def validate_config(config: dict, saved_configs: list[dict]) -> dict:
        """Reject overlapping reply targets before persisting bot settings.

        Args:
            config: Submitted employee bot settings.
            saved_configs: All configured platform instances.

        Returns:
            Canonical employee settings with exclusive enabled targets.
        """
        return normalize_bot_config(config, saved_configs)

    def __init__(self, platform_config, platform_settings, event_queue):
        super().__init__(platform_config, event_queue)
        self.route = bot_route(platform_config)
        if self.shared_account is None:
            raise WorkerError("Enable the Feishu employee plugin before creating bots.")
        self.connection = self.shared_account
        self._inbound_tasks: set[asyncio.Task] = set()
        self._closed = False
        # shortcut: in-memory per session, empty after restart; persisted history would
        # need an async read before each event is created.
        self._recent: OrderedDict[str, deque[str]] = OrderedDict()

    @property
    def worker(self):
        return self.connection.worker

    @property
    def employee_status(self):
        return self.connection.employee_status

    @property
    def data_dir(self):
        return self.connection.data_dir

    def meta(self):
        return PlatformMetadata(
            TYPE,
            "Feishu employee account",
            str(self.config["id"]),
            adapter_display_name="飞书数字员工",
            support_streaming_message=True,
        )

    async def run(self):
        try:
            await self.connection.attach(self)
            # Canceling one logical bot must never cancel the shared worker.
            await asyncio.shield(self.connection._worker_task)
        finally:
            await self.terminate()

    def receive(self, data):
        if self._closed:
            return
        task = asyncio.create_task(self.handle_inbound(data))
        self._inbound_tasks.add(task)
        task.add_done_callback(self._inbound_tasks.discard)

    def _check_target(self, chat_id, chat_type=None, peer_id=None):
        if not chat_id:
            raise ValueError("A conversation is required.")
        if chat_type == "group" or chat_id in self.route["group_chat_ids"]:
            allowed = chat_id in self.route["group_chat_ids"]
        elif chat_type == "p2p":
            allowed = peer_id in self.route["private_user_ids"]
        else:
            # The shared worker validates proactive private peers from its durable inbox.
            allowed = bool(self.route["private_user_ids"])
        if not allowed:
            raise ValueError("This conversation is outside the bot's reply scope.")

    def create_inbound_event(self, data):
        account = self.employee_status.get("account") or {}
        if (
            not account.get("open_id")
            or not account.get("tenant_key")
            or data.get("self_id") != account["open_id"]
            or data.get("tenant_key") != account["tenant_key"]
        ):
            raise ValueError("Feishu account or tenant does not match this instance.")
        if data.get("bot_id") != self.config["id"]:
            raise ValueError("This message belongs to another bot.")
        self._check_target(
            data.get("chat_id"), data.get("chat_type"), data.get("peer_id")
        )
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
        group_name = str(data.get("chat_name") or "")
        if message.group_id:
            message.group = Group(message.group_id, group_name or None)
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
            "bot_id": self.config["id"],
            "peer_id": str(data.get("peer_id") or ""),
            "chat_type": data["chat_type"],
            "chat_id": data["chat_id"],
            "thread_id": thread,
            "reply_to": message.message_id,
            "inbound_id": message.message_id,
        }
        event = EmployeeMessageEvent(message, self, target)
        event.set_extra("_session_resolved", True)
        event.set_extra(
            RETRIEVAL_QUERY_EXTRA,
            self._retrieval_query(
                message.session_id,
                group_name,
                f"{message.sender.nickname or '对方'}: {text.strip()}",
            ),
        )
        event.set_extra("feishu_parent_id", str(data.get("parent_id") or ""))
        event.set_extra("feishu_root_id", str(data.get("root_id") or ""))
        for path in paths:
            event.track_temporary_local_file(path)
        return event

    def _remember(self, session_id: str, line: str) -> deque[str]:
        recent = self._recent.setdefault(session_id, deque(maxlen=RECENT_LINES))
        self._recent.move_to_end(session_id)
        while len(self._recent) > RECENT_SESSIONS:
            self._recent.popitem(last=False)
        recent.append(line[:LINE_CHARS])
        return recent

    def _retrieval_query(self, session_id: str, group_name: str, line: str) -> str:
        """Lead with this line, then the group name and recent lines, newest first."""
        earlier = list(self._recent.get(session_id, ()))
        self._remember(session_id, line)
        parts = [
            line[:CURRENT_CHARS],
            *([f"群聊：{group_name}"[:LINE_CHARS]] if group_name else []),
            *reversed(earlier),
        ]
        query = parts[0]
        for part in parts[1:]:
            if len(query) + 1 + len(part) > QUERY_CHARS:
                break
            query += "\n" + part
        return query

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
                    "bot_id": self.config["id"],
                    "message_id": str(data.get("message_id", "")),
                    "outcome": outcome,
                }
                if error:
                    params["error"] = error
                await self.worker.request("complete", params, timeout=5)
            except (WorkerError, OSError):
                pass

    async def send_chain(self, chain, target, event=None):
        self._check_target(
            target.get("chat_id"), target.get("chat_type"), target.get("peer_id")
        )
        if target.get("bot_id") != self.config["id"]:
            raise ValueError("A bot cannot send another bot's reply.")
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable.")
        parts = []
        text = "".join(part.text for part in chain.chain if isinstance(part, Plain))
        if text.strip():
            format_config = deepcopy(RenderConfig())
            for level in range(1, 7):
                setattr(format_config.markdown_symbol, f"heading_level_{level}", "")
            text, entities = convert(text, latex_escape=False, config=format_config)
            encoded = text.encode("utf-16-le")
            links = (item for item in entities if item.type == "text_link" and item.url)
            # Entity offsets use UTF-16 units; insert from the end to keep them stable.
            for link in sorted(
                links, key=lambda item: item.offset + item.length, reverse=True
            ):
                start, end = link.offset * 2, (link.offset + link.length) * 2
                if encoded[start:end].decode("utf-16-le") != link.url:
                    encoded = (
                        encoded[:end]
                        + f" ({link.url})".encode("utf-16-le")
                        + encoded[end:]
                    )
            text = encoded.decode("utf-16-le")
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
        if event is not None and text.strip():
            self._remember(event.session_id, f"我: {text.strip()}")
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
            {"bot_id": self.config["id"], "chat_id": values[2], "thread_id": values[3]},
        )
        await super().send_by_session(session, message_chain)

    async def terminate(self):
        if self._closed:
            return
        self._closed = True
        await self.connection.detach(self)
        for task in tuple(self._inbound_tasks):
            task.cancel()
        await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
