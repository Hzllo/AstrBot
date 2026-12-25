"""Private reminders and actionable bot items for the current HaulBot owner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from astrbot.core.db.attention import OPEN, AttentionStore, ItemConflict
from astrbot.core.db.po import InboxItem, TodayReminder
from astrbot.core.platform.message_session import (
    build_thread_unified_msg_origin,
    build_webchat_unified_msg_origin,
)

if TYPE_CHECKING:
    from astrbot.core.db import BaseDatabase
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, _FeishuTurn

Mode = Literal["ask", "auto", "full"]
MODES = ("ask", "auto", "full")
APPROVAL_SECONDS = 180


class ActionDenied(PermissionError):
    """The operation must not be dispatched, including on authorization failure."""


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


@dataclass
class Pending:
    scope: ActionScope
    item: InboxItem
    revision: int
    preview: str
    target: str | None
    decision: asyncio.Future[bool]


class Attention:
    def __init__(self, db: BaseDatabase, config: dict) -> None:
        self.store = AttentionStore(db)
        self.config = config
        self.pending: dict[str, Pending] = {}
        self._lock = asyncio.Lock()
        self.login: _FeishuTurn | None = None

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
    ) -> InboxItem:
        """Bots can update their own work, but never answer or approve for the owner."""
        scope.check()
        if status not in (*OPEN, "done", "canceled"):
            raise ValueError("Invalid inbox status.")
        if follow_up is not None and (
            status != "waiting" or not time.time() < follow_up < 253402300800
        ):
            raise ValueError("A follow-up needs a future time and waiting status.")
        title, content = checked_text(title, 120), checked_text(content, 2000)
        if item_id:
            item = await self.store.get(scope.owner, item_id, version)
            if (
                item.kind != "task"
                or item.umo != scope.umo
                or item.status not in OPEN
                or item.status == "needs_you"
                and status != "needs_you"
            ):
                raise ItemConflict
            return await self.store.change(
                item,
                title=title,
                content=content,
                status=status,
                follow_up=follow_up,
                answer=None,
            )
        item = InboxItem(
            owner=scope.owner,
            umo=scope.umo,
            session_id=scope.session_id,
            kind="task",
            title=title,
            content=content,
            status=status,
            mode_limit=(await self.snapshot(scope))["limit"],
            updated=time.time(),
            follow_up=follow_up,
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

    async def _settle(self, request: Pending, status: str) -> None:
        request.item = await self.store.change(request.item, status=status)
        request.decision.set_result(status == "working")

    async def decide(self, owner: str, item_id: str, version: int, allow: bool) -> None:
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
            if revision != request.revision or time.time() >= request.item.expires:
                await self._settle(request, "expired")
                raise ItemConflict
            await self._settle(request, "working" if allow else "canceled")

    async def authorize(
        self,
        scope: ActionScope,
        *,
        name: str,
        preview: str,
        key: str,
        safe: str = "full",
        target: str | None = None,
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
                policy_revision=revision,
                updated=now,
                expires=now + APPROVAL_SECONDS,
            )
            request = Pending(
                scope,
                item,
                revision,
                preview,
                target,
                asyncio.get_running_loop().create_future(),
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
                remaining = item.expires - time.time()
                if remaining <= 0:
                    raise ActionDenied("Approval expired. Do not retry automatically.")
                await asyncio.wait([request.decision], timeout=min(remaining, 1))
            if not request.decision.result():
                raise ActionDenied("Not approved. Do not retry automatically.")
            _, latest = await self.store.permission(scope.owner, scope.policy_key)
            scope.check()
            if latest != revision or time.time() >= item.expires:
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
                or time.time() >= approved.expires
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
