"""Private reminders and actionable bot items for the current HaulBot owner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astrbot.core import logger
from astrbot.core.db.attention import OPEN, AttentionStore, ItemConflict
from astrbot.core.db.po import Attachment, InboxItem, TodayReminder
from astrbot.core.platform.message_session import (
    build_thread_unified_msg_origin,
    build_webchat_unified_msg_origin,
)
from astrbot.core.umo_alias import is_local_chat_umo
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.asyncio_utils import finish_owned

if TYPE_CHECKING:
    from collections.abc import Callable

    from astrbot.core.agent.output import OutputComponent
    from astrbot.core.db import BaseDatabase
    from astrbot.core.db.po import InboxTaskContext
    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, _FeishuTurn

Mode = Literal["ask", "auto", "full"]
MODES = ("ask", "auto", "full")
TASK_SUCCESSES = ("done", "waiting")
TASK_RESULTS = (*TASK_SUCCESSES, "canceled")


def valid_approval_minutes(minutes: object, now: float) -> bool:
    """Keep the computed deadline representable through the year 9999."""
    return type(minutes) is int and 1 <= minutes <= (253402300799 - now) // 60


class ActionDenied(PermissionError):
    """The operation must not be dispatched, including on authorization failure."""


def log_inbox_error(operation: str, reference: str, error: Exception) -> None:
    """Trace unexpected failures without model output or database parameters."""
    frames = ""
    if not isinstance(error, (ActionDenied, TimeoutError, ValueError)):
        frames = " ".join(
            f"{Path(frame.f_code.co_filename).name}:{lineno}:{frame.f_code.co_name}"
            for frame, lineno in traceback.walk_tb(error.__traceback__)
        )
    logger.warning(
        "Inbox %s failed ref=%s error_type=%s frames=%s",
        operation,
        reference,
        type(error).__name__,
        frames,
    )


class ReplyAttachmentError(ValueError):
    """The delivery failure was recorded where the attachment was saved."""


class ActionRevised(ActionDenied):
    """A new owner instruction replaces the pending call in this agent turn."""

    def __init__(self, answer: str | None, attachments: list[dict]) -> None:
        super().__init__("The owner changed the request. This action was not executed.")
        self.answer = answer
        self.attachments = attachments


def fingerprint(*values: object) -> str:
    return hashlib.sha256(
        json.dumps(
            values, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def stricter(first: str, second: str) -> str:
    return MODES[min(MODES.index(first), MODES.index(second))]


@dataclass(frozen=True)
class ActionScope:
    """Host-supplied identity. A scheduled task never carries a live credential."""

    owner: str
    umo: str
    session_id: str
    login: _FeishuTurn | None = field(default=None, repr=False)
    limit: str = "full"
    stop: asyncio.Event | None = field(default=None, repr=False)
    parent_umo: str = ""
    run_ended: asyncio.Event | None = field(default=None, repr=False)
    cron_run_id: int | None = None

    @property
    def policy_key(self) -> str:
        return self.parent_umo or self.umo

    def check(self) -> None:
        if (
            not self.owner
            or (
                self.login
                and (self.login.owner != self.owner or not self.login.current())
            )
            or (self.stop and self.stop.is_set())
            or (self.run_ended and self.run_ended.is_set())
        ):
            raise ActionDenied("The operation is no longer active.")


def inbox_login(event: AstrMessageEvent) -> _FeishuTurn | None:
    """Return the owner of the working task claimed for this exact conversation."""
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
    from astrbot.core.platform.astr_message_event import _FeishuTurn

    if not isinstance(event, AgentWakeupEvent) or not (item := event.inbox_item):
        return None
    scope = event.get_extra("action_scope")
    if (
        not isinstance(scope, ActionScope)
        or not isinstance(scope.login, _FeishuTurn)
        or item.id != event.source_id
        or item.owner != scope.owner
        or item.umo != scope.umo
        or item.umo != event.unified_msg_origin
        or not item.session_id
        or item.session_id != scope.session_id
        or item.kind != "task"
        or item.status != "working"
        or item.delivery is not None
    ):
        return None
    scope.check()
    return scope.login


def owner_chat_login(event: AstrMessageEvent) -> _FeishuTurn | None:
    """Recognize direct owner input and answers to the owner's local chat tasks."""
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, _FeishuTurn

    if not isinstance(event, AstrMessageEvent):
        return None
    try:
        if event.get_extra("inbox_exchange") and is_local_chat_umo(
            event.unified_msg_origin
        ):
            return inbox_login(event)
        login = event.get_extra("feishu_turn")
        if not isinstance(login, _FeishuTurn) or not login.owns_chat_input(event):
            return None
        scope = event.get_extra("action_scope")
        if scope is not None:
            if (
                not isinstance(scope, ActionScope)
                or scope.login is not login
                or scope.umo != event.unified_msg_origin
            ):
                return None
            scope.check()
        return login
    except ActionDenied:
        return None


def owner_chat_instruction(event: AstrMessageEvent) -> str:
    """Use only the owner's words, never the generated question or tool arguments."""
    from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent

    if not owner_chat_login(event):
        return ""
    if isinstance(event, AgentWakeupEvent):
        item = event.inbox_request
        if not item or not item.answer:
            return ""
        if not (context := item.task_context):
            return item.answer.strip()
        return "\n".join(
            [context["instruction"], *context.get("clarifications", ())]
        ).strip()
    return event.message_obj.message_str.strip()


@dataclass
class Pending:
    scope: ActionScope
    item: InboxItem
    revision: int
    preview: str
    target: str | None
    decision: asyncio.Future[bool]
    in_tool: bool
    label: str | None
    attachments: list[dict] = field(default_factory=list)


class InboxReport(TypedDict):
    title: str
    content: str
    status: str
    follow_up: float | None
    suggestions: list[str]
    recommendation: str | None


@dataclass(repr=False)
class InboxExchange:
    """One local card answer and the output owned by its processing receipt."""

    answer: list[dict]
    output: dict[str | OutputComponent | tuple[str, str], dict] = field(
        default_factory=dict
    )
    reply: list[dict] | None = None
    result: tuple[InboxItem, InboxReport] | None = None
    copies: dict[str, Path] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def capture(
        self,
        db: BaseDatabase,
        event: AstrMessageEvent,
        chain: MessageChain,
        *,
        from_tool: bool,
    ) -> None:
        """Copy visible media before the tool or pipeline removes temporary files."""
        from astrbot.core.agent.output import PathMedia
        from astrbot.core.agent_output_content import content_from_chain
        from astrbot.core.message.components import (
            ActionRow,
            File,
            Image,
            InteractiveView,
            Plain,
            Record,
            Video,
        )
        from astrbot.core.message.interactive_ui import view_scope
        from astrbot.core.platform.sources.webchat.message_parts_helper import (
            message_chain_to_storage_message_parts,
        )
        from astrbot.core.utils.media_utils import file_uri_to_path

        scope = event.get_extra("action_scope")
        _, session, _, history = view_scope(event)
        staged = self.output

        async def save(path: str, kind: str, mime: str) -> Attachment | None:
            async def register() -> Attachment | None:
                attachment = await db.insert_attachment(path, kind, mime)
                if attachment:
                    self.copies[attachment.attachment_id] = Path(path)
                return attachment

            # A committed copy must be tracked before cancellation reaches cleanup.
            return await finish_owned(asyncio.create_task(register()))

        async def storage_part(single: MessageChain) -> dict:
            (part,) = await message_chain_to_storage_message_parts(
                single,
                session_id=session,
                history_platform_id=history,
                insert_attachment=save,
                attachments_dir=Path(get_astrbot_data_path()) / "attachments",
            )
            return part

        parts = []
        seen = set()
        failed = False
        for component in chain.chain:
            if isinstance(component, Plain) and component.text:
                part = {"type": "plain", "text": component.text}
                if from_tool:
                    staged[component.text] = part
                else:
                    staged.pop(component.text, None)
                    parts.append(part)
                continue
            if isinstance(component, (InteractiveView, ActionRow)):
                scope.check()
                part = await storage_part(chain.derive([component]))
                if isinstance(component, InteractiveView):
                    staged[("view", component.view_id)] = part
                else:
                    staged[("row", fingerprint(part))] = part
                continue
            if not isinstance(component, (Image, File, Record, Video)):
                continue
            try:
                scope.check()
                single = chain.derive([component])
                # A reply can include the same file a tool already handed back.
                (key,) = content_from_chain(single)
                path = None
                if isinstance(key.source, PathMedia):
                    path = Path(file_uri_to_path(key.source.path))
                    key = key.model_copy(update={"source": PathMedia(path=str(path))})
                if key in seen:
                    continue
                seen.add(key)
                if not from_tool and key in staged:
                    # Temporary tool files may have gone away or been overwritten.
                    previous = staged.pop(key)
                    if path is None or not await asyncio.to_thread(path.is_file):
                        parts.append(previous)
                        continue
                part = await storage_part(single)
            except Exception as exc:
                # Keep the visible text without confirming a partial delivery.
                failed = True
                self.result = None
                log_inbox_error("attachment", str(event.message_obj.message_id), exc)
                continue
            if from_tool:
                staged[key] = part
            else:
                parts.append(part)
        if not from_tool:
            self.reply = [*parts, *staged.values()]
        elif failed:
            raise ReplyAttachmentError("The reply attachment could not be saved.")

    def prepare_attachments(self) -> None:
        """Check staged copies and merge inline media with its cached version."""
        if not self.reply:
            return

        def label(part: dict) -> tuple[str, str | None]:
            return part["type"], part["filename"] if part["type"] == "file" else None

        counts = Counter(label(part) for part in self.reply)
        seen = set()
        reply = []
        for part in self.reply:
            if attachment_id := part.get("attachment_id"):
                try:
                    with self.copies[attachment_id].open("rb") as stream:
                        group = label(part)
                        if counts[group] > 1:
                            key = group, hashlib.file_digest(stream, "sha256").digest()
                            if key in seen:
                                continue
                            seen.add(key)
                except OSError as exc:
                    self.result = None
                    log_inbox_error("attachment", attachment_id, exc)
                    continue
            reply.append(part)
        self.reply = reply

    async def discard_copies(self, db: BaseDatabase, reference: str) -> None:
        """Release only the copies that did not become part of chat history."""
        if not self.copies:
            return
        try:
            await db.delete_attachments(list(self.copies))
        except Exception as exc:
            log_inbox_error("discard attachments", reference, exc)
        for path in self.copies.values():
            try:
                await asyncio.to_thread(path.unlink, missing_ok=True)
            except OSError as exc:
                log_inbox_error("discard copy", reference, exc)


class Attention:
    def __init__(
        self,
        db: BaseDatabase,
        config: dict,
        get_config: Callable[[str], dict] | None = None,
    ) -> None:
        self.get_config = get_config
        self.store = AttentionStore(db)
        self.config = config
        self.pending: dict[str, Pending] = {}
        self.resuming: Counter[tuple[str, str]] = Counter()
        self.running: dict[asyncio.Task[None], asyncio.Future[None]] = {}
        self._lock = asyncio.Lock()
        self.login: _FeishuTurn | None = None

    def approval_deadline(self, scope: ActionScope, now: float) -> float | None:
        config = self.get_config(scope.policy_key) if self.get_config else self.config
        settings = config.get("provider_settings", {})
        if not settings.get("approval_time_limited", False):
            return None
        minutes = settings.get("approval_timeout_minutes", 3)
        if not valid_approval_minutes(minutes, now):
            raise ActionDenied("Invalid approval timeout.")
        return now + minutes * 60

    def today(self) -> str:
        name = self.config.get("timezone")
        try:
            zone = ZoneInfo(name) if name else None
        except (ZoneInfoNotFoundError, ValueError):
            zone = None
        return datetime.now(zone).date().isoformat()

    def current_login(self) -> _FeishuTurn | None:
        return self.login if self.login and self.login.current() else None

    async def thread_parent(self, umo: str, thread_id: str) -> tuple[str, str]:
        """Apply the parent chat's policy without redirecting the thread's messages."""
        thread = await self.store.db.get_webchat_thread_by_id(thread_id)
        if (
            not thread
            or build_thread_unified_msg_origin(thread.creator, thread_id) != umo
        ):
            raise ActionDenied("Thread unavailable.")
        parent = await self.store.db.get_platform_session_by_id(
            thread.parent_session_id
        )
        if not parent or parent.creator != thread.creator:
            raise ActionDenied("Parent chat unavailable.")
        return build_webchat_unified_msg_origin(parent), parent.session_id

    async def bind(self, event: AstrMessageEvent) -> ActionScope | None:
        """Use only host identities. API keys and unbound wakeups have no inbox."""
        from astrbot.core.utils.active_event_registry import active_event_registry

        umo = event.unified_msg_origin
        scope = event.get_extra("action_scope")
        if isinstance(scope, ActionScope):
            scope.check()
            if scope.umo != umo:
                raise ActionDenied("Conversation changed.")
            if scope.stop is None:
                scope = replace(
                    scope, stop=active_event_registry.get_background_stop_signal(event)
                )
                event.set_extra("action_scope", scope)
            return scope
        session_id = event.get_extra("view_session_id", "")
        parent_umo = ""
        if event.get_extra("view_history_platform_id") == "webchat_thread":
            parent_umo, session_id = await self.thread_parent(umo, session_id)
        login = event.get_extra("feishu_turn")
        if (
            not login
            and event.event_kind == "message"
            and event.get_platform_name() != "webchat"
            and event.get_extra("_api_key_allow_admin_role") is None
            and any(
                bot.get("id") == event.get_platform_id() == umo.partition(":")[0]
                for bot in self.config.get("platform", [])
                if isinstance(bot, dict)
            )
        ):
            login = self.current_login()
        if getattr(login, "owner", None):
            # Delegated and background calls keep at least the originating turn's limit.
            initial, _ = await self.store.permission(login.owner, parent_umo or umo)
            scope = ActionScope(
                login.owner,
                umo,
                session_id,
                login,
                parent_umo=parent_umo,
                limit=initial,
                stop=active_event_registry.get_background_stop_signal(event),
            )
            scope.check()
            event.set_extra("action_scope", scope)
            return scope
        if await self.store.has_restrictions(parent_umo or umo):
            raise ActionDenied(
                "A signed-in owner is required for this restricted session."
            )
        return None

    async def restricted(self, scope: ActionScope) -> bool:
        mode, _ = await self.store.permission(scope.owner, scope.policy_key)
        scope.check()
        return stricter(mode, scope.limit) != "full"

    async def snapshot(self, scope: ActionScope) -> dict[str, str]:
        scope.check()
        mode, _ = await self.store.permission(scope.owner, scope.policy_key)
        return {
            "owner": scope.owner,
            "umo": scope.umo,
            "session_id": scope.session_id,
            "parent_umo": scope.parent_umo,
            "limit": stricter(scope.limit, mode),
        }

    def restore(self, saved: dict, *, require_login: bool = True) -> ActionScope:
        """Prevent a job from executing with another account's current providers."""
        login = self.current_login()
        if require_login and (not login or login.owner != saved["owner"]):
            raise ActionDenied("The saved task's account is not signed in.")
        scope = ActionScope(
            saved["owner"],
            saved["umo"],
            saved["session_id"],
            login if require_login else None,
            saved["limit"],
            parent_umo=saved["parent_umo"],
        )
        scope.check()
        return scope

    async def add_reminder(
        self, scope: ActionScope, title: str, content: str, source_id: str
    ) -> None:
        scope.check()
        title, content = checked_text(title, 120), checked_text(content, 2000)
        day = self.today()
        await self.store.add_reminder(
            TodayReminder(
                id=fingerprint(scope.owner, day, scope.umo, source_id, title, content),
                owner=scope.owner,
                day=day,
                title=title,
                content=content,
                created=time.time(),
            )
        )

    def track_work(self, event: AstrMessageEvent, item: InboxItem) -> None:
        """Only this execution can leave its own outstanding revisions interrupted."""
        if item.status != "working" and (inbox := event.get_extra("inbox_turn")):
            inbox.reported[item.id] = item
        if item.status == "needs_you" and (
            execution := event.get_extra("cron_execution")
        ):
            execution.run.item_id = item.id
        working = event.get_extra("working_items")
        if working is None:
            if item.status != "working":
                return
            working = {}
            event.set_extra("working_items", working)
            receipt = event.request_processing_receipt()
            if event.get_extra("inbox_exchange"):
                self.resuming[item.owner, item.id] += 1
            task = asyncio.create_task(self._settle_work(event, receipt, working, item))
            self.running[task] = receipt
            task.add_done_callback(self.running.pop)
        if item.status == "working":
            working[item.id] = item
        else:
            working.pop(item.id, None)

    async def drain(self) -> None:
        """After pipeline shutdown, interrupt unclaimed receipts and finish writes."""
        for receipt in self.running.values():
            receipt.cancel()
        await asyncio.gather(*self.running, return_exceptions=True)

    async def capture_reply(
        self, event: AstrMessageEvent, chain: MessageChain, *, from_tool: bool = False
    ) -> None:
        """Include sends already in progress, then close the reply to late output."""
        exchange: InboxExchange = event.get_extra("inbox_exchange")
        try:
            async with exchange.lock:
                if (
                    exchange.reply is not None
                    or event.request_processing_receipt().done()
                ):
                    raise RuntimeError("The card reply is already closed.")
                await exchange.capture(self.store.db, event, chain, from_tool=from_tool)
        except (asyncio.CancelledError, ReplyAttachmentError):
            if exchange.reply is None:
                exchange.result = None
                if from_tool and (report := event.get_extra("report_tool_outcome")):
                    report("failed")
            raise

    async def _settle_work(
        self,
        event: AstrMessageEvent,
        receipt: asyncio.Future[None],
        working: dict[str, InboxItem],
        initial: InboxItem,
    ) -> None:
        status = "unknown"
        try:
            await receipt
            if event.get_extra("agent_failed") or event.get_extra(
                "_third_party_runner_error"
            ):
                status = "failed"
        except asyncio.CancelledError:
            pass
        except Exception:
            status = "failed"
        exchange: InboxExchange | None = event.get_extra("inbox_exchange")
        if exchange:
            try:
                async with exchange.lock:
                    completed = not receipt.cancelled() and status != "failed"
                    if completed and exchange.copies:
                        await asyncio.to_thread(exchange.prepare_attachments)
                    if completed and exchange.reply:
                        scope = event.get_extra("action_scope")
                        scope.check()
                        await self.store.append_exchange(
                            scope,
                            exchange.answer,
                            exchange.reply,
                            exchange.result,
                            answered_at=initial.updated,
                        )
                        for part in exchange.reply:
                            if attachment_id := part.get("attachment_id"):
                                exchange.copies.pop(attachment_id, None)
                        if exchange.result:
                            working.pop(initial.id, None)
            except Exception as exc:
                log_inbox_error("history", initial.id, exc)
            finally:
                # A follow-up can be answered before the previous reply is saved.
                key = initial.owner, initial.id
                self.resuming[key] -= 1
                if not self.resuming[key]:
                    del self.resuming[key]
            await exchange.discard_copies(self.store.db, initial.id)
        for item in working.values():
            try:
                await self.store.change(item, status=status)
            except ItemConflict:
                continue
            except Exception as exc:
                log_inbox_error("settlement", item.id, exc)

    async def report(
        self,
        scope: ActionScope,
        *,
        title: str,
        content: str,
        status: str,
        item_id: str = "",
        version: int = 0,
        follow_up: float | None = None,
        suggestions: list[str] | None = None,
        recommendation: str | None = None,
        task_context: InboxTaskContext | None = None,
    ) -> InboxItem:
        """Bots can update their own work, but never answer or approve for the owner."""
        scope.check()
        fields = checked_report(
            title, content, status, follow_up, suggestions, recommendation
        )
        if item_id:
            item = await self.store.get(scope.owner, item_id, version)
            if (
                item.kind != "task"
                or item.delivery is not None
                or item.umo != scope.umo
                or item.status not in OPEN
                or item.status == "needs_you"
                and status != "needs_you"
            ):
                raise ItemConflict
            return await self.store.change(item, **fields, answer=None)
        item = InboxItem(
            owner=scope.owner,
            umo=scope.umo,
            session_id=scope.session_id,
            kind="task",
            task_context=task_context,
            mode_limit=(await self.snapshot(scope))["limit"],
            updated=time.time(),
            **fields,
        )
        await self.store.create(item)
        return item

    async def set_mode(self, scope: ActionScope, mode: Mode, version: int) -> None:
        if mode not in MODES:
            raise ValueError("Invalid approval mode.")
        async with self._lock:
            scope.check()
            await self.store.change_permission(
                scope.owner, scope.policy_key, mode, version
            )
            for request in list(self.pending.values()):
                if (
                    request.scope.owner == scope.owner
                    and request.scope.policy_key == scope.policy_key
                    and not request.decision.done()
                ):
                    await self._settle(request, "expired")

    async def _settle(
        self, request: Pending, status: str, answer: str | None = None
    ) -> None:
        request.item = await self.store.change(
            request.item, status=status, answer=answer
        )
        request.decision.set_result(status == "working")

    async def decide(
        self,
        owner: str,
        item_id: str,
        version: int,
        allow: bool,
        *,
        answer: str | None = None,
        attachments: list[dict] | None = None,
    ) -> None:
        if allow and (answer is not None or attachments):
            raise ItemConflict
        if answer is not None:
            answer = checked_text(answer, 2000)
        async with self._lock:
            request = self.pending.get(item_id)
            if (
                not request
                or request.scope.owner != owner
                or request.decision.done()
                or request.item.version != version
            ):
                raise ItemConflict
            scope = request.scope
            _, revision = await self.store.permission(owner, scope.policy_key)
            scope.check()
            if revision != request.revision or (
                request.item.expires is not None and time.time() >= request.item.expires
            ):
                await self._settle(request, "expired")
                raise ItemConflict
            request.attachments = attachments or []
            await self._settle(request, "working" if allow else "canceled", answer)

    async def authorize(
        self,
        scope: ActionScope,
        *,
        name: str,
        preview: str,
        key: str,
        safe: str = "full",
        target: str | None = None,
        in_tool: bool = False,
        label: str | None = None,
    ) -> InboxItem | None:
        """Pause only the original invocation. An approval cannot start a new call."""
        async with self._lock:
            mode, revision = await self.store.permission(scope.owner, scope.policy_key)
            scope.check()
            if MODES.index(stricter(mode, scope.limit)) >= MODES.index(safe):
                return None
            now = time.time()
            item = InboxItem(
                owner=scope.owner,
                umo=scope.umo,
                session_id=scope.session_id,
                kind="approval",
                title=name,
                content="",
                status="needs_you",
                request_key=key,
                mode_limit=stricter(mode, scope.limit),
                policy_revision=revision,
                updated=now,
                expires=self.approval_deadline(scope, now),
            )
            request = Pending(
                scope,
                item,
                revision,
                preview,
                target,
                asyncio.get_running_loop().create_future(),
                in_tool,
                label,
            )
            self.pending[item.id] = request
            try:
                await self.store.create(item)
            except BaseException:
                self.pending.pop(item.id, None)
                raise
        claimed = False
        try:
            while not request.decision.done():
                scope.check()
                remaining = (
                    item.expires - time.time() if item.expires is not None else 1
                )
                if remaining <= 0:
                    raise ActionDenied("Approval expired. Do not retry automatically.")
                await asyncio.wait([request.decision], timeout=min(remaining, 1))
            if not request.decision.result():
                if request.in_tool and (request.item.answer or request.attachments):
                    scope.check()
                    raise ActionRevised(request.item.answer, request.attachments)
                raise ActionDenied("Not approved. Do not retry automatically.")
            _, latest = await self.store.permission(scope.owner, scope.policy_key)
            scope.check()
            if latest != revision or (
                item.expires is not None and time.time() >= item.expires
            ):
                raise ActionDenied("Approval is no longer valid.")
            claimed = True
            return request.item
        finally:
            async with self._lock:
                self.pending.pop(item.id, None)
                if not claimed and request.item.status in ("needs_you", "working"):
                    await self.store.change(request.item, status="expired")

    async def check_dispatch(
        self, scope: ActionScope, approved: InboxItem | None, safe: str = "full"
    ) -> None:
        """Recheck the policy after asynchronous tool-start observers."""
        mode, revision = await self.store.permission(scope.owner, scope.policy_key)
        if approved:
            if (
                approved.owner != scope.owner
                or approved.umo != scope.umo
                or approved.policy_revision != revision
                or (approved.expires is not None and time.time() >= approved.expires)
            ):
                raise ActionDenied("The approval changed before dispatch.")
        elif MODES.index(stricter(mode, scope.limit)) < MODES.index(safe):
            raise ActionDenied("The operation now requires approval.")
        scope.check()

    async def finish(self, approved: InboxItem | None, status: str) -> None:
        if approved is not None:
            await self.store.change(approved, status=status)


def checked_text(value: str, limit: int) -> str:
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError(f"Text must contain 1 to {limit} characters.")
    return value.strip()


def checked_report(
    title: str,
    content: str,
    status: str,
    follow_up: float | None = None,
    suggestions: list[str] | None = None,
    recommendation: str | None = None,
) -> InboxReport:
    """Validate both a proposed outcome and its eventual write."""
    if status not in (*OPEN, "done", "canceled"):
        raise ValueError("Invalid inbox status.")
    if follow_up is not None and (
        status != "waiting" or not time.time() < follow_up < 253402300800
    ):
        raise ValueError("A follow-up needs a future time and waiting status.")
    title, content = checked_text(title, 120), checked_text(content, 2000)
    choices, reason = checked_options(suggestions, recommendation)
    if choices and status != "needs_you":
        raise ValueError("Only questions accept suggested replies.")
    return {
        "title": title,
        "content": content,
        "status": status,
        "follow_up": follow_up,
        "suggestions": choices,
        "recommendation": reason,
    }


def checked_options(suggestions, recommendation):
    """When the bot can explain a preference, put that option first."""
    if suggestions is None:
        suggestions = []
    if not isinstance(suggestions, list) or len(suggestions) > 4:
        raise ValueError("Provide a list of up to four suggested replies.")
    choices = [checked_text(choice, 80) for choice in suggestions]
    if len(set(choices)) != len(choices):
        raise ValueError("Provide distinct suggested replies.")
    if recommendation and not choices:
        raise ValueError("A recommendation needs a suggested reply.")
    return choices, checked_text(recommendation, 200) if recommendation else None
