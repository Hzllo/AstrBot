"""Employee account transport using the host's ordinary message pipeline."""

import asyncio
import json
import re
import time
import traceback
from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote
from uuid import uuid4

from telegramify_markdown import RenderConfig, convert

from astrbot.api import logger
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
from astrbot.core.attention import ActionDenied, ActionScope, fingerprint
from astrbot.core.db.attention import ItemConflict
from astrbot.core.db.po import InboxItem
from astrbot.core.memory.agent import TURN_PERMISSION_EXTRA
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import (
    RETRIEVAL_QUERY_EXTRA,
    current_message_event,
)
from astrbot.core.platform.astrbot_message import Group
from astrbot.core.platform.register import platform_cls_map, register_platform_adapter
from astrbot.core.platform.sources.webchat.message_parts_helper import (
    strip_message_parts_path_fields,
)
from astrbot.core.umo_alias import is_local_chat_umo

from .connection import REPLY_MODES, EmployeeConnection, bot_route, normalize_bot_config
from .media import prepare_attachment
from .reply_policy import (
    PRIVATE_CONTENT,
    ReplyContext,
    RuleRecord,
    chat_owner,
    choose_reply,
    classify,
    guarded_history,
    inbound_reply_tool,
    rule_scope,
    rules,
    send_denial,
)
from .worker_client import WorkerError, confirmed_delivery

if TYPE_CHECKING:
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.cron.execution import CronExecution, TaskSchedule
    from astrbot.core.db import BaseDatabase
    from astrbot.core.star.context import Context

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
    "reply_mode": "smart",
    "reply_delay_seconds": 60,
    "name": "",
    "group_targets": [],
    "private_targets": [],
}
SCHEMA = {
    "reply_mode": {
        "type": "string",
        "description": "回复选项",
        "options": list(REPLY_MODES),
        "labels": ["智能判断", "不回复", "自动回复"],
    },
    "reply_delay_seconds": {
        "type": "number",
        "description": "消息等待时间（秒）",
        "hint": "同一会话在这段时间内没有新消息后，才交给 Agent 处理。默认 60 秒。",
        "default": 60,
        "min": 0,
    },
    "group_targets": {
        "type": "list",
        "description": "回复的群聊",
        "hint": "默认只响应群内真实 @ 本人的消息。智能判断下可为指定群明确设置无需 @ 的规则。",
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


def matches_recipient(target: dict, chat_id: str, user_id: str) -> bool:
    """A supplied recipient may confirm, but never replace, the resolved chat."""
    if user_id:
        return not chat_id and user_id == target.get("peer_id")
    return not chat_id or chat_id == target["chat_id"]


def employee_session_id(account: dict, chat: str, thread: str = "") -> str:
    return "/".join(
        quote(value, safe="")
        for value in (account["tenant_key"], account["open_id"], chat, thread)
    )


@dataclass
class Review:
    """A single claimed question, bound to the original message until settlement."""

    item: InboxItem
    status: str = "needs_you"
    text: str | None = None
    reply_id: str | None = None


@dataclass(frozen=True)
class ReplyPolicy:
    origin: str
    decision: str
    reason: str
    rules: dict[str, RuleRecord]


class EmployeeMessageEvent(AstrMessageEvent):
    def __init__(
        self,
        message: AstrBotMessage,
        adapter: "FeishuEmployeeAdapter",
        target: dict[str, str],
        *,
        unmentioned: bool,
    ):
        super().__init__(
            message.message_str, message, adapter.meta(), message.session_id
        )
        self.adapter = adapter
        self.target = target
        self.incoming_event_id = "employee:" + fingerprint(
            self.unified_msg_origin, target["inbound_id"]
        )
        raw = message.raw_message
        self.unmentioned = unmentioned
        if unmentioned:
            self.is_wake = self.is_at_or_wake_command = True
        self.login = None
        self.discussion = ReplyContext(self)
        self.quote_text = next(
            (p.message_str for p in message.message if isinstance(p, Reply)), ""
        )
        if PRIVATE_CONTENT.search(self.quote_text) or len(self.quote_text) > 2000:
            self.quote_text = ""
        # Missing quotes and attachments still require the owner's decision.
        self.plain_question = (
            message.message_str.strip()
            if raw.get("message_type") == "text"
            and not raw.get("attachments")
            and (
                not raw.get("parent_id")
                or (
                    self.quote_text
                    and raw.get("reply", {}).get("message_type") == "text"
                )
            )
            and all(
                not isinstance(p, At) or p.qq == message.self_id
                for p in message.message
            )
            else ""
        )
        self.set_extra("defer_reply", True)
        self.set_extra("read_only_reply", True)
        self.policy: ReplyPolicy | None = None

    def allows_reply_tool(self, tool: "FunctionTool") -> bool:
        return inbound_reply_tool(
            tool, allow_recall=self.get_extra("reply_recall") is True
        )

    async def send(self, message: MessageChain) -> None:
        # Errors, progress, commands and tool output never constitute an employee reply.
        return

    def reply_history(self, entries):
        # The same chat also contains private ChatUI instructions and unsent drafts.
        return [
            row["message"]
            for row in entries
            if row["id"].startswith("employee:") and row["id"] != self.incoming_event_id
        ][-8:]

    async def prepare_reply(self, context: "Context") -> bool:
        adapter = self.adapter
        mode = adapter.route["reply_mode"]
        attention = context.attention
        login = attention.current_login()
        self.login = login
        origin = self.unified_msg_origin
        account = adapter.employee_status.get("account") or {}
        target_id = self.target["peer_id"] or self.target["chat_id"]
        self.context = context
        review = self.message_obj.raw_message.get("review")
        decision, reason, current = mode, "", {}
        if mode == "smart" and login and (not review or self.unmentioned):
            self.rule_scope = rule_scope(
                login.owner, adapter.meta().id, account, target_id
            )
            current = await rules(
                attention.store.db, self.rule_scope, unmentioned_only=self.unmentioned
            )
            if not review:
                decision, reason = await choose_reply(context, self, current)
        if self.unmentioned:
            if not current or decision == "off" or not login.current():
                return False
            adapter.set_retrieval_query(self)
        history = context.conversations
        self.cid = await history.get_curr_conversation_id(origin)
        conversation = (
            await history.db.conversation_store.get_metadata(self.cid)
            if self.cid
            else None
        )
        if not conversation or conversation.umo != origin:
            self.cid = await history.new_conversation(origin)
        if review:
            if login and mode == "smart":
                self.policy = ReplyPolicy(
                    origin, "ask", "群聊有新补充，请重新确认。", current
                )
            return False
        await history.append_message(
            f"{self.get_sender_name() or self.get_sender_id()}：{self.message_obj.message_str or '[附件]'}",
            cid=self.cid,
            message_id=self.incoming_event_id,
        )
        if mode == "off" or decision == "off" or not login:
            return False
        if not login.current():
            return False
        self.policy = ReplyPolicy(origin, decision, reason, current)
        self.set_extra("reply_recall", mode == "auto")
        if mode == "smart":
            self.set_extra("inbox_question", {})
        if decision == "auto" and reason:
            self.set_extra("reply_instruction", reason)
        return True

    async def finish_reply(self) -> str:
        policy = self.policy
        if not policy or not self.login:
            return "cancelled"
        attention, login = self.context.attention, self.login
        origin, decision, reason = policy.origin, policy.decision, policy.reason
        adapter = self.adapter
        if not login.current() or self.unified_msg_origin != origin or adapter._closed:
            return "cancelled"
        adapter.session_target(self.session)
        if (
            adapter.route["reply_mode"] == "smart"
            and (decision == "auto" or self.unmentioned)
            and await rules(
                attention.store.db, self.rule_scope, unmentioned_only=self.unmentioned
            )
            != policy.rules
        ):
            if self.unmentioned:
                return "cancelled"
            decision, reason = "ask", "回复规则已变更，请你确认。"
        if adapter.route["reply_mode"] == "smart" and (
            self.get_extra("inbox_question") or self.discussion.failed
        ):
            decision, reason = "ask", "需要你确认关联信息或处理方式。"
        draft = (self.get_extra("final_reply") or "").strip()
        if not draft or PRIVATE_CONTENT.search(draft):
            draft = ""
            if adapter.route["reply_mode"] != "smart":
                return "failed"
            decision = "ask"
            reason = reason or "暂无可发送的建议，请告诉我接下来怎么做。"
        if not login.current() or adapter._closed:
            return "cancelled"
        if decision == "auto":
            try:
                receipt = await adapter.send_chain(
                    MessageChain([Plain(draft)]), self.target, self
                )
            except WorkerError as exc:
                if exc.code == "HUMAN_TAKEOVER":
                    return "cancelled"
                if (
                    exc.code != "REPLY_CHANGED"
                    or adapter.route["reply_mode"] != "smart"
                ):
                    raise
                decision, reason, draft = (
                    "ask",
                    "群聊有新补充或无法核实最新消息，请重新确认。",
                    "",
                )
            else:
                await adapter.record_reply(
                    self.context,
                    self.cid,
                    origin,
                    draft,
                    receipt,
                    self.get_extra(TURN_PERMISSION_EXTRA) if login.current() else None,
                )
                return "completed"
        if decision != "ask":
            return "cancelled"
        options = self.get_extra("inbox_question", {})
        reason = options.get("content", reason)
        recipient = adapter.target_name(self.target)
        question = self.message_obj.message_str.strip()
        if PRIVATE_CONTENT.search(question):
            question = "[消息含私密链接或凭据，请在飞书查看]"
        sender = self.get_sender_name() or self.get_sender_id()
        key = fingerprint("employee_reply", origin, self.target["inbound_id"])
        item = InboxItem(
            id=key,
            request_key=key,
            owner=login.owner,
            umo=origin,
            session_id="",
            kind="task",
            status="needs_you",
            updated=time.time(),
            title=f"{adapter.config.get('name') or adapter.meta().id} · {recipient}"[
                :120
            ],
            content=f"{sender}：{question[:1600] or '[附件]'}",
            suggestions=options.get("suggestions", []),
            recommendation=options.get("recommendation"),
            delivery={
                "recipient": recipient,
                "cid": self.cid,
                "source": self.target["inbound_id"],
                "peer_id": self.target["peer_id"],
                "feedback": reason,
                "draft": draft if len(draft) <= 2000 else "",
            },
        )
        await attention.store.create(item)
        await adapter.record_review(self.context, item, "pending", note=reason)
        return "pending_reply"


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
            allowed = (
                not peer_id
                and chat_type != "p2p"
                and chat_id in self.route["group_chat_ids"]
            )
        elif chat_type == "p2p":
            allowed = peer_id in self.route["private_user_ids"]
        else:
            # The shared worker validates proactive private peers from its durable inbox.
            allowed = bool(self.route["private_user_ids"])
        if not allowed:
            raise ValueError("This conversation is outside the bot's reply scope.")

    def create_inbound_event(self, data: dict[str, Any]) -> EmployeeMessageEvent | None:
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
        mentions = data.get("mentions") or []
        unmentioned = (
            data.get("chat_type") == "group"
            and data.get("mentions") == []
            and data.get("message_type") == "text"
            and not data.get("attachments")
            and self.route["reply_mode"] == "smart"
            and (data["bot_id"], data["chat_id"]) in self.connection.unmentioned_groups
        )
        if (
            (
                data.get("chat_type") == "group"
                and not unmentioned
                and not any(
                    isinstance(m, dict) and m.get("id") == account["open_id"]
                    for m in mentions
                )
            )
            or (
                data.get("chat_type") == "p2p"
                and data.get("peer_id") != data.get("sender_id")
            )
            or not data.get("message_id")
            or not data.get("sender_id")
            or data["sender_id"] == account["open_id"]
            or data.get("chat_type") not in {"p2p", "group"}
        ):
            raise ValueError("Invalid Feishu inbound identity or message.")
        if unmentioned and not self.connection.accepts_unmentioned(
            data["bot_id"], data["chat_id"]
        ):
            return None
        text = message_text(data.get("content", ""), data.get("message_type", "text"))
        if data.get("preceding"):
            text = "\n".join(
                [*(message_text(part, "text") for part in data["preceding"]), text]
            )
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
            message.group = Group(
                message.group_id,
                group_name or self.target_name({"chat_id": message.group_id}),
            )
        message.message_id = str(data["message_id"])
        message.message, message.message_str, message.raw_message = (
            components,
            text.strip(),
            data,
        )
        thread = str(data.get("thread_id") or "")
        message.session_id = employee_session_id(account, data["chat_id"], thread)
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
        event = EmployeeMessageEvent(message, self, target, unmentioned=unmentioned)
        event.set_extra("_session_resolved", True)
        if not event.unmentioned:
            self.set_retrieval_query(event)
        event.set_extra("feishu_parent_id", str(data.get("parent_id") or ""))
        event.set_extra("feishu_root_id", str(data.get("root_id") or ""))
        for path in paths:
            event.track_temporary_local_file(path)
        return event

    def set_retrieval_query(self, event: EmployeeMessageEvent) -> None:
        message = event.message_obj
        event.set_extra(
            RETRIEVAL_QUERY_EXTRA,
            self._retrieval_query(
                message.session_id,
                str(message.raw_message.get("chat_name") or ""),
                f"{message.sender.nickname or '对方'}: {message.message_str}",
            ),
        )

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
        decision, pages = "filtered", 0
        try:
            if event := self.create_inbound_event(data):
                receipt = event.request_processing_receipt()
                self.commit_event(event)
                await receipt
                if event.policy:
                    decision = event.policy.decision
                    pages = event.discussion.pages
                    outcome = await event.finish_reply()
        except asyncio.CancelledError:
            outcome = "cancelled"
        except Exception as exc:
            outcome, error = "failed", "Host could not process this Feishu message."
            logger.error(
                "Feishu inbound processing failed error_type=%s\n%s",
                type(exc).__name__,
                "".join(traceback.format_tb(exc.__traceback__)),
            )
        logger.info(
            "Feishu reply decision=%s outcome=%s extra_pages=%d",
            decision,
            outcome,
            pages,
        )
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

    def _mention(self, target, user):
        if (
            not re.fullmatch(r"ou_[\w-]+|all", user, re.ASCII)
            or target["chat_id"] not in self.route["group_chat_ids"]
        ):
            raise ValueError("只能在已配置的群中提及群成员。")
        label = "所有人" if user == "all" else ""
        return f'<at user_id="{user}">{label}</at>'

    async def send_chain(self, chain, target, event=None, *, owner_event=None):
        self._check_target(
            target.get("chat_id"), target.get("chat_type"), target.get("peer_id")
        )
        if target.get("bot_id") != self.config["id"]:
            raise ValueError("A bot cannot send another bot's reply.")
        if self.worker is None or self._closed:
            raise WorkerError("Feishu worker is unavailable.")
        parts = []
        text = "".join(part.text for part in chain.chain if isinstance(part, Plain))
        if PRIVATE_CONTENT.search(text):
            raise ValueError("请不要发送敏感信息或内嵌媒体链接。")
        if text.strip() and not owner_event:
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
        mentions = []
        for part in chain.chain:
            if isinstance(part, At):
                mentions.append(str(part.qq))
            elif not isinstance(part, (Plain, Image, File, Reply)):
                raise ValueError(
                    "This Feishu employee channel supports text, images and files."
                )
        if mentions:
            text = " ".join([*(self._mention(target, user) for user in mentions), text])
        if text.strip():
            parts.append({"kind": "text", "text": text})
            if (
                owner_event
                and not owner_event.get_extra("cron_execution")
                and any(user != "all" for user in mentions)
            ):
                parts[-1]["verify_mentions"] = True
        receipts = []
        with TemporaryDirectory(prefix="employee-") as directory:
            for part in chain.chain:
                if isinstance(part, (Image, File)):
                    parts.append(await prepare_attachment(part, directory, len(parts)))
            if not parts:
                raise ValueError("没有可发送的内容。")
            for index, part in enumerate(parts):
                if owner_event:
                    if not chat_owner(owner_event).current() or self._closed:
                        raise ActionDenied("当前登录或机器人已失效。")
                    key = fingerprint(
                        target, owner_event.message_obj.message_id, index
                    )[:50]
                elif target.get("inbound_id"):
                    key = fingerprint(target, index, part)[:50]
                else:
                    key = uuid4().hex
                try:
                    result = await self.worker.request(
                        "send", {**target, **part, "idempotency_key": key}
                    )
                    if not confirmed_delivery(result):
                        raise WorkerError(
                            "Feishu did not confirm employee message delivery."
                        )
                except asyncio.CancelledError:
                    # The tool timeout can cancel this await after the worker sent it.
                    if owner_event and (
                        execution := owner_event.get_extra("cron_execution")
                    ):
                        execution.run.status, execution.run.reason = (
                            "unknown",
                            "unconfirmed",
                        )
                    raise
                except (WorkerError, OSError) as exc:
                    if not owner_event or (
                        not receipts
                        and isinstance(exc, WorkerError)
                        and exc.code
                        in (
                            "INVALID_SEND",
                            "CHAT_NOT_ALLOWED",
                            "NOT_RUNNING",
                            "RESOURCE_DENIED",
                        )
                    ):
                        raise
                    raise WorkerError(
                        f"共 {len(parts)} 项，飞书已确认 {len(receipts)} 项。第 {index + 1} 项未确认，后续未发送。请先在飞书核对，不要直接重发。",
                        code="DELIVERY_UNCERTAIN",
                    ) from exc
                if part.get("verify_mentions") and sorted(
                    result.get("mention_ids", [])
                ) != sorted(mentions):
                    raise WorkerError(
                        "消息已发出，但未确认正确提及指定成员。请在群里核对，不要重复发送。",
                        code="DELIVERY_UNCERTAIN",
                    )
                receipts.append(
                    {"kind": part["kind"], "message_id": result["message_id"]}
                )
                if part["kind"] == "text" and result.get("mention_all") is True:
                    receipts[-1]["mention_all"] = True
                if event is not None and part["kind"] == "text":
                    self._remember(event.session_id, f"我: {text.strip()}")
        return {
            "identity": "user",
            "message_id": receipts[0]["message_id"],
            "receipts": receipts,
        }

    async def get_session_display_name(
        self, session: MessageSession, db: "BaseDatabase"
    ) -> str:
        """Resolve the selected chat from the employee binding, never a local alias."""
        try:
            return self.target_name(await self.resolved_target(session))
        except (ValueError, WorkerError, OSError):
            return ""

    async def resolved_target(
        self, session: MessageSession, binding: dict | None = None
    ) -> dict:
        target = self.session_target(session, binding)
        if session.message_type == MessageType.FRIEND_MESSAGE:
            if self.worker is None:
                raise WorkerError("当前飞书连接不可用。")
            peer = (await self.worker.request("session.target", target)).get("peer_id")
            if (
                self.connection.adapters.get(target["bot_id"]) is not self
                or self._closed
            ):
                raise WorkerError("当前飞书机器人已变更。", code="CHAT_NOT_ALLOWED")
            self._check_target(target["chat_id"], "p2p", peer)
            target["peer_id"] = peer
        return target

    async def send_from_chat(self, context, event, chain, chat_id="", user_id=""):
        login = chat_owner(event)
        if event.get_extra("employee_chat") != event.unified_msg_origin:
            raise ActionDenied("当前会话已变更，请重新指定收件人。")
        if event.get_extra("employee_receipt"):
            raise ActionDenied("本次外发已处理，请核对回执，不要重复发送。")
        # Reserve the whole turn before the first await, including parallel tool calls.
        event.set_extra(
            "employee_receipt", "未发送。无法确认当前会话的绑定，请检查机器人和账号。"
        )
        target = await self.resolved_target(event.session)
        recipient = self.target_name(target)

        def denied(reason: str) -> ActionDenied:
            message = f"未发送到「{recipient}」。{reason}"
            event.set_extra("employee_receipt", message)
            return ActionDenied(message)

        if not matches_recipient(target, chat_id, user_id):
            raise denied("指定的收件人与当前会话不符。")
        text = "".join(p.text for p in chain.chain if isinstance(p, Plain))
        mentions = [str(p.qq) for p in chain.chain if isinstance(p, At)]
        media = [
            "image" if isinstance(p, Image) else "file"
            for p in chain.chain
            if isinstance(p, (Image, File))
        ]
        if PRIVATE_CONTENT.search(text) or len(set(mentions)) != len(mentions):
            raise denied("请移除私密链接或重复提及。")
        if reason := await send_denial(
            context,
            event,
            recipient,
            text,
            mentions,
            media,
        ):
            raise denied(reason)
        binding = await self.connection.cli_identity(
            login,
            scheduled_event=event if isinstance(event, AgentWakeupEvent) else None,
        )
        current = self.session_target(event.session, binding)
        if any(target.get(key) != value for key, value in current.items()):
            raise denied("当前会话已变更。")
        try:
            if review := event.get_extra("employee_review"):
                if media or not text.strip():
                    raise denied("当前待回复消息只能发送文字，请先确认回复正文。")
                text = " ".join(
                    [*(self._mention(target, user) for user in mentions), text]
                )
                receipt = await self._dispatch_review(login, review, current, text)
            else:
                receipt = await self.send_chain(chain, target, owner_event=event)
        except (ValueError, WorkerError) as exc:
            event.set_extra("employee_receipt", str(exc))
            if execution := event.get_extra("cron_execution"):
                if isinstance(exc, WorkerError) and exc.code == "DELIVERY_UNCERTAIN":
                    execution.run.status, execution.run.reason = (
                        "unknown",
                        "unconfirmed",
                    )
                else:
                    execution.run.status, execution.run.reason = "failed", "delivery"
            raise
        mentioned = (
            "all" in mentions and receipt["receipts"][0].get("mention_all") is True
        )
        if execution := event.get_extra("cron_execution"):
            execution.run.message_id = receipt["message_id"]
            execution.run.mention_all = mentioned
            if "all" in mentions:
                execution.expected_delivery = "mention_all"
        confirmed = len(receipt["receipts"])
        summary = f"飞书已确认向「{recipient}」发送 {confirmed} 条消息。"
        if "all" in mentions:
            summary += (
                "已 @所有人。"
                if mentioned
                else "未确认 @所有人，请在群里核对，不要重复发送。"
            )
        event.set_extra("employee_receipt", summary)
        if report := event.get_extra("report_tool_outcome"):
            report("failed" if "all" in mentions and not mentioned else "delivered")
        return receipt

    def session_target(self, session: MessageSession, binding=None) -> dict:
        values = [unquote(value) for value in session.session_id.split("/")]
        account = self.employee_status.get("account") or {}
        if (
            self._closed
            or not self.config.get("enable", True)
            or session.platform_id != self.meta().id
            or (
                binding is not None
                and any(
                    account.get(k) != binding.get(k) for k in ("tenant_key", "open_id")
                )
            )
            or len(values) != 4
            or values[:2]
            != [
                account.get("tenant_key"),
                account.get("open_id"),
            ]
        ):
            raise ValueError("Feishu session belongs to another employee or tenant.")
        self._check_target(values[2])
        expected = (
            MessageType.GROUP_MESSAGE
            if values[2] in self.route["group_chat_ids"]
            else MessageType.FRIEND_MESSAGE
        )
        if session.message_type != expected:
            raise ValueError("Feishu session type does not match the selected chat.")
        return {
            "bot_id": self.config["id"],
            "chat_id": values[2],
            "thread_id": values[3],
        }

    async def prepare_scheduled_task(
        self,
        context: "Context",
        scope: ActionScope,
        instruction: str,
        note: str,
        schedule: "TaskSchedule",
        expected_delivery: str | None,
    ) -> tuple[MessageSession, dict[str, object]]:
        """Resolve the owner's instruction once. Neither the model tool nor the UI selects a route."""
        session = MessageSession.from_str(scope.umo)
        local = is_local_chat_umo(scope.umo)
        if self._closed or session.platform_id != self.meta().id:
            raise ActionDenied("CRON_TARGET_UNAVAILABLE")
        groups = self.config.get("group_targets", []) if local else []
        try:
            if not local:
                target = await self.resolved_target(session)
            decision = await classify(
                context,
                scope.umo,
                'Return {"kind":"task"} for an active task or {"kind":"mentions"} ONLY for '
                "checking a group for new @me messages under existing reply rules. A scheduled "
                "announcement, business query, summary, or message to others is a task. "
                'For required sends include "delivery":"message" or "delivery":"mention_all" '
                "when everyone must be mentioned. Omit delivery for checks. "
                "The owner must explicitly authorize the task and destination. For a chat request "
                "verify the requested time or recurrence matches the schedule. An owner filling "
                "the form (from_form=true) enters timing separately. When previous is present, "
                "keep the original action and recipient. For a chat edit require change_request "
                "to authorize exactly the new timing relative to previous, including any switch "
                "between one-time and recurring. Old timing cannot authorize a change. "
                "A bound chat may be called this chat. Never change it. In a local chat, include "
                '"group" with the exact assigned group name or ID explicitly named by the owner. '
                'Use {"kind":"local"} for work needing no external chat. Return {} for an '
                "ambiguous target, quotations, examples or inconsistencies. The note is not authorization.",
                owner=instruction,
                note=note,
                schedule=schedule,
                bound_chat=None if local else self.target_name(target),
                groups=groups,
            )
            kind = decision.get("kind")
            if local and decision == {"kind": "local"} and not expected_delivery:
                return session, {}
            delivery = decision.get("delivery")
            if (
                kind not in ("mentions", "task")
                or delivery not in (None, "message", "mention_all")
                or (kind == "mentions" and (expected_delivery or delivery))
                or (expected_delivery and delivery and expected_delivery != delivery)
            ):
                raise ActionDenied("CRON_OWNER_INSTRUCTION_REQUIRED")
            if self.connection.adapters.get(session.platform_id) is not self:
                raise ActionDenied("CRON_TARGET_UNAVAILABLE")
            binding = await self.connection.cli_identity(scope.login)
            if local:
                group = decision.get("group")
                matches = [
                    row
                    for row in groups
                    if group in (row["name"], row["id"])
                    and group
                    and group in instruction
                ]
                if len(matches) != 1:
                    raise ActionDenied("CRON_UNIQUE_TARGET_REQUIRED")
                session = MessageSession(
                    self.meta().id,
                    MessageType.GROUP_MESSAGE,
                    employee_session_id(binding, matches[0]["id"]),
                )
            elif "group" in decision:
                raise ActionDenied("CRON_FIXED_TARGET")
            target = self.session_target(session, binding)
            if kind == "mentions" and (
                session.message_type != MessageType.GROUP_MESSAGE or target["thread_id"]
            ):
                raise ActionDenied("CRON_GROUP_REQUIRED")
            return session, {"check_inbox": kind == "mentions", "delivery": delivery}
        except ActionDenied:
            raise
        except (WorkerError, OSError, ValueError) as exc:
            raise ActionDenied("CRON_TARGET_UNAVAILABLE") from exc

    async def prepare_scheduled_wakeup(
        self,
        event: "AgentWakeupEvent",
        scope: ActionScope | None,
        execution: "CronExecution",
    ) -> None:
        """Check today's identity and permissions even for schedules saved by earlier releases."""
        run = execution.run
        if (
            not scope
            or not scope.login
            or not execution.instruction
            or not execution.platform
        ):
            run.status, run.reason = "failed", "instruction"
            return
        data = execution.platform["data"]
        if is_local_chat_umo(scope.umo):
            if data:
                run.status, run.reason = "failed", "target"
            return
        if not self.worker or self.connection.adapters.get(self.meta().id) is not self:
            run.status, run.reason = "failed", "target"
            return
        try:
            binding = await self.connection.cli_identity(
                scope.login, scheduled_event=event
            )
            target = await self.resolved_target(event.session, binding)
            scope.check()
            if not data.get("check_inbox"):
                execution.require_message_id = True
                execution.send_tools.add("feishu_send_message")
                execution.expected_delivery = execution.expected_delivery or str(
                    data.get("delivery") or ""
                )
                event.set_extra("employee_chat", scope.umo)
                event.set_extra("inbox_steps", [])
                return
            if (
                event.session.message_type != MessageType.GROUP_MESSAGE
                or target["thread_id"]
                or execution.expected_delivery
            ):
                run.status, run.reason = "failed", "target"
                return
            async with guarded_history(
                event.context_obj,
                event,
                scope,
                summary=execution.instruction,
                key=fingerprint(run.job_id, run.id),
            ):
                result = await self.worker.request(
                    "group.reconcile",
                    {
                        **target,
                        "tenant_key": binding["tenant_key"],
                        "self_id": binding["open_id"],
                    },
                )
                if (
                    not isinstance(result, dict)
                    or type(result.get("queued")) is not int
                ):
                    raise WorkerError("Invalid history result.")
            run.status = "completed"
            if result.get("catching_up"):
                run.reason = "catching_up"
            elif result.get("reused"):
                run.reason = "checked_recently"
            else:
                run.reason = "queued" if result["queued"] else "checked"
        except ActionDenied:
            raise
        except ValueError:
            run.status, run.reason = "failed", "target"
        except (WorkerError, OSError) as exc:
            code = getattr(exc, "code", "")
            run.status = "failed"
            if code in {
                "AUTH_REQUIRED",
                "MISSING_SCOPE",
                "IDENTITY_MISMATCH",
                "ACCOUNT_CHANGED",
            }:
                run.reason = "authorization"
            elif code in {"CHAT_NOT_ALLOWED", "NOT_RUNNING"}:
                run.reason = "target"
            else:
                run.reason = "read_failed"

    def target_name(self, target):
        target_id = target.get("peer_id") or target["chat_id"]
        return next(
            (
                item["name"]
                for item in self.config.get("group_targets", [])
                + self.config.get("private_targets", [])
                if item["id"] == target_id
            ),
            "名称未知",
        )

    async def refresh_replies(self, store, items) -> bool:
        if self.worker is None or self._closed:
            return False
        changed = False
        for start in range(0, len(items), 500):
            batch = items[start : start + 500]
            try:
                states = await self.worker.request(
                    "reply.states",
                    {
                        "bot_id": self.meta().id,
                        "ids": [item.delivery["source"] for item in batch],
                    },
                    timeout=3,
                )
            except (WorkerError, TimeoutError, OSError):
                return changed
            for item in batch:
                status = states.get(item.delivery["source"])
                if status in ("dispatched", "pending_reply", None):
                    continue
                try:
                    if isinstance(status, dict):
                        revision = status.get("revision")
                        if not revision or revision == item.delivery.get("revision"):
                            continue
                        feedback = [
                            "群聊有新补充或无法核实最新消息，请核对后重新答复。"
                        ]
                        for text in reversed(status["changes"]):
                            if text and not PRIVATE_CONTENT.search(text):
                                feedback.append(text)
                            else:
                                feedback.append("[请在飞书查看]")
                        await store.change(
                            item,
                            suggestions=[],
                            recommendation=None,
                            delivery={
                                **item.delivery,
                                "revision": revision,
                                "draft": "",
                                "feedback": "\n".join(feedback),
                            },
                        )
                    else:
                        await store.change(
                            item,
                            status={
                                "answered": "done",
                                "completed": "done",
                                "uncertain": "unknown",
                                "cancelled": "canceled",
                            }.get(status, "expired"),
                        )
                    changed = True
                except ItemConflict:
                    continue
        return changed

    @staticmethod
    async def record_reply(context, cid, origin, text, receipt, permission=None):
        try:
            writer = await context.conversations.create_event_writer(
                cid, unified_msg_origin=origin, link_display=False
            )
            # Only a confirmed answer can enter memory under the original turn's consent.
            if permission is not None:
                if permission.get("allowed") is True:
                    permission = await context.memory_manager.capture_permission(
                        writer,
                        owner=permission["owner"],
                        prompt=permission.get("input"),
                    )
                await writer.start_turn(
                    {"kind": "agent", "umo": origin, "haulbot_memory": permission}
                )
            status = "failed"
            try:
                await writer.append_message(
                    {"role": "assistant", "content": text},
                    event_id="employee:" + fingerprint(origin, receipt["message_id"]),
                )
                status = "completed"
            finally:
                if permission is not None:
                    await writer.finish_turn(status)
        except Exception as exc:
            # Losing the transcript must never cause a confirmed delivery to be replayed.
            logger.warning(
                "Employee reply history was not saved (%s).", type(exc).__name__
            )

    async def _review_target(self, login, item):
        if (
            login.owner != item.owner
            or not login.current()
            or self.route["reply_mode"] != "smart"
        ):
            raise ItemConflict
        try:
            binding = await self.connection.cli_identity(login)
            target = self.session_target(MessageSession.from_str(item.umo), binding)
            peer = item.delivery["peer_id"]
            self._check_target(target["chat_id"], "p2p" if peer else "group", peer)
        except (WorkerError, OSError, ValueError) as exc:
            raise ItemConflict from exc
        if not login.current():
            raise ItemConflict
        return target

    async def continue_reply(
        self, context, login, item, username, session_id, instruction, attachments
    ):
        """A dashboard answer gets a normal local chat turn with the original bot's tools."""
        await self._review_target(login, item)
        webchat = context.get_platform_inst("webchat")
        if not webchat or not session_id:
            raise ItemConflict
        parts = [{"type": "plain", "text": instruction}] if instruction else []
        parts.extend(attachments)
        message = await webchat.convert_message(
            (
                username,
                session_id,
                {
                    "message": parts,
                    "message_id": uuid4().hex,
                    "_chatui_origin": True,
                    "_feishu_turn": login,
                    "_bot_umo": item.umo,
                    "_employee_chat": True,
                    "_platform_history_id": "",
                },
            )
        )
        event = webchat.create_event(message)
        mode, _ = await context.attention.store.permission(item.owner, item.umo)
        scope = ActionScope(item.owner, item.umo, session_id, login, mode)
        scope.check()
        event.set_extra("action_scope", scope)
        review = Review(await context.attention.store.change(item, status="working"))
        event.set_extra("employee_review", review)
        event.set_extra("private_conversation_id", item.delivery["cid"])
        event.set_extra("inbox_steps", [])
        event.set_extra("inbox_question", {})
        receipt = event.request_processing_receipt()
        try:
            await self.record_review(
                context,
                item,
                "instruction",
                message=strip_message_parts_path_fields(parts),
            )
            scope.check()
            webchat.commit_event(event)
        except (Exception, asyncio.CancelledError):
            await context.attention.store.change(review.item, status="needs_you")
            raise
        task = asyncio.create_task(self._finish_turn(context, event, receipt))
        self._inbound_tasks.add(task)
        task.add_done_callback(self._inbound_tasks.discard)

    async def _finish_turn(self, context, event, receipt):
        review = event.get_extra("employee_review")
        try:
            await receipt
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Inbox turn failed (%s).", type(exc).__name__)
        question = event.get_extra("inbox_question")
        note = question.get("content") or event.get_extra("final_reply")
        await self._finish_review(
            context,
            review,
            question=question,
            note=note if note and review.status == "needs_you" else "",
            steps=event.get_extra("inbox_steps"),
            rule=event.get_extra("saved_rule"),
        )

    async def decide_reply(self, context, login, item, action):
        """Quick actions only submit the stored suggestion or decline the reply."""
        target = await self._review_target(login, item)
        text = item.delivery["draft"] if action == "send" else None
        if (
            action not in ("send", "cancel")
            or action == "send"
            and (not text or PRIVATE_CONTENT.search(text))
        ):
            raise ItemConflict
        review = Review(await context.attention.store.change(item, status="working"))
        try:
            await self._dispatch_review(login, review, target, text)
        except WorkerError as exc:
            raise ItemConflict from exc
        finally:
            await self._finish_review(context, review)

    async def _dispatch_review(self, login, review, target, text):
        item = review.item
        if (
            not login.current()
            or login.owner != item.owner
            or self._closed
            or self.route["reply_mode"] != "smart"
            or self.session_target(MessageSession.from_str(item.umo)) != target
        ):
            raise ItemConflict
        review.status = "unknown"
        review.text = text
        try:
            result = await self.worker.request(
                "reply.decide",
                {
                    **target,
                    "message_id": item.delivery["source"],
                    **(
                        {"revision": item.delivery["revision"]}
                        if "revision" in item.delivery
                        else {}
                    ),
                    "action": "send" if text else "cancel",
                    "text": text,
                },
            )
        except (WorkerError, OSError) as exc:
            code = getattr(exc, "code", None)
            if code in ("HUMAN_TAKEOVER", "INBOUND_NOT_READY", "REPLY_CHANGED"):
                review.status = "needs_you"
            elif code in ("INBOUND_NOT_ACTIVE", "DELIVERY_CANCELLED"):
                review.status = "expired"
            elif code in ("INVALID_SEND", "CHAT_NOT_ALLOWED", "NOT_RUNNING"):
                review.status = "failed"
            if review.status == "unknown":
                raise WorkerError(
                    "飞书未确认发送结果，请先核实，不要重发。",
                    code="DELIVERY_UNCERTAIN",
                ) from exc
            raise WorkerError("未发送，请检查原消息和飞书状态。", code=code) from exc
        if not text:
            review.status = "canceled"
            return
        if not confirmed_delivery(result):
            raise WorkerError(
                "飞书未确认发送结果，请先核实，不要重发。", code="DELIVERY_UNCERTAIN"
            )
        review.status = "done"
        review.reply_id = result["message_id"]
        return {
            **result,
            "receipts": [
                {
                    "kind": "text",
                    "message_id": review.reply_id,
                    "mention_all": result.get("mention_all") is True,
                }
            ],
        }

    async def _finish_review(self, context, review, *, question=None, **details):
        item = review.item
        if review.reply_id:
            await self.record_reply(
                context,
                item.delivery["cid"],
                item.umo,
                review.text,
                {"message_id": review.reply_id},
            )
        await self.record_review(
            context,
            item,
            review.status,
            reply_id=review.reply_id,
            started=item.updated,
            **details,
        )
        delivery = item.delivery
        if review.status == "needs_you" and question is not None:
            # New input supersedes the original draft and any earlier choices.
            delivery = {**delivery, "draft": "", "feedback": details["note"][:2000]}
        else:
            question = {}
        await context.attention.store.change(
            item,
            status=review.status,
            delivery=delivery,
            suggestions=question.get("suggestions", []),
            recommendation=question.get("recommendation"),
            answer=review.text if review.status in ("done", "unknown") else None,
        )

    @staticmethod
    async def record_review(context, item, status, **details):
        # Plugin events are local display data, never part of the model's message history.
        if reply_id := details.get("reply_id"):
            details["reply_id"] = "employee:" + fingerprint(item.umo, reply_id)
        try:
            await context.conversations.append_plugin_event(
                "haulbot_feishu_employee.review",
                {
                    "owner": item.owner,
                    "source": "employee:"
                    + fingerprint(item.umo, item.delivery["source"]),
                    "status": status,
                    **details,
                },
                cid=item.delivery["cid"],
            )
        except Exception as exc:
            logger.warning(
                "Employee review history was not saved (%s).", type(exc).__name__
            )

    async def send_by_session(
        self, session: MessageSession, message_chain: MessageChain
    ):
        event = current_message_event.get()
        if event and (
            event.get_extra("defer_reply") is True
            or event.get_extra("employee_chat")
            or (isinstance(event, AgentWakeupEvent) and event.source == "inbox")
        ):
            raise ActionDenied("请通过当前会话的发送工具处理飞书消息。")
        await self.send_chain(message_chain, self.session_target(session))
        await super().send_by_session(session, message_chain)

    async def terminate(self):
        if self._closed:
            return
        self._closed = True
        await self.connection.detach(self)
        for task in tuple(self._inbound_tasks):
            task.cancel()
        await asyncio.gather(*self._inbound_tasks, return_exceptions=True)
