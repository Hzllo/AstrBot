"""Account-scoped storage for independent reminders, inbox items and permissions."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import col, desc, select, update

from .po import (
    InboxItem,
    InteractiveViewRecord,
    PlatformMessageHistory,
    PlatformSession,
    SessionPermission,
    TodayReminder,
    WebChatThread,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from astrbot.core.attention import ActionScope, InboxReport

    from . import BaseDatabase

OPEN = ("needs_you", "working", "waiting")
# A restarted or restored process cannot resume an earlier tool invocation.
INTERRUPTED_APPROVALS = {"needs_you": "expired", "working": "unknown"}


class ItemConflict(ValueError):
    """The item no longer exists, is not owned by this caller, or has changed."""


class AttentionStore:
    def __init__(self, db: BaseDatabase) -> None:
        self.db = db

    async def add_reminder(self, reminder: TodayReminder) -> None:
        async with self.db.get_db() as session, session.begin():
            await session.execute(
                insert(TodayReminder)
                .values(**reminder.model_dump())
                .on_conflict_do_nothing(index_elements=["id"])
            )

    async def reminders(self, owner: str, day: str) -> list[TodayReminder]:
        async with self.db.get_db() as session:
            rows = await session.scalars(
                select(TodayReminder)
                .where(
                    TodayReminder.owner == owner,
                    TodayReminder.day == day,
                    col(TodayReminder.acknowledged).is_(False),
                )
                .order_by(desc(TodayReminder.created))
            )
            return list(rows)

    async def acknowledge(self, owner: str, reminder_id: str) -> None:
        async with self.db.get_db() as session, session.begin():
            await session.execute(
                update(TodayReminder)
                .where(TodayReminder.owner == owner, TodayReminder.id == reminder_id)
                .values(acknowledged=True)
            )

    async def permission(self, owner: str, umo: str) -> tuple[str, int]:
        async with self.db.get_db() as session:
            policy = await session.get(SessionPermission, (owner, umo))
            return (policy.mode, policy.version) if policy else ("full", 0)

    async def has_restrictions(self, umo: str) -> bool:
        async with self.db.get_db() as session:
            return (
                await session.scalar(
                    select(SessionPermission.owner)
                    .where(
                        SessionPermission.umo == umo, SessionPermission.mode != "full"
                    )
                    .limit(1)
                )
            ) is not None

    async def change_permission(
        self, owner: str, umo: str, mode: str, version: int
    ) -> None:
        async with self.db.get_db() as session, session.begin():
            if version == 0:
                stmt = (
                    insert(SessionPermission)
                    .values(owner=owner, umo=umo, mode=mode, version=1)
                    .on_conflict_do_nothing()
                )
            else:
                stmt = (
                    update(SessionPermission)
                    .where(
                        SessionPermission.owner == owner,
                        SessionPermission.umo == umo,
                        SessionPermission.version == version,
                    )
                    .values(mode=mode, version=version + 1)
                )
            if (await session.execute(stmt)).rowcount != 1:
                raise ItemConflict

    async def recover(self) -> None:
        """A new process cannot resume the old process's live tool calls."""
        async with self.db.get_db() as session, session.begin():
            await session.execute(
                update(InboxItem)
                .where(
                    InboxItem.kind == "task",
                    InboxItem.status == "working",
                )
                .values(
                    status="unknown", version=InboxItem.version + 1, updated=time.time()
                )
            )
            for previous, status in INTERRUPTED_APPROVALS.items():
                await session.execute(
                    update(InboxItem)
                    .where(InboxItem.kind == "approval", InboxItem.status == previous)
                    .values(
                        status=status,
                        version=InboxItem.version + 1,
                        updated=time.time(),
                    )
                )

    async def inbox(
        self, owner: str, *, closed_limit: int = 40, pending_umo: str | None = None
    ) -> list[InboxItem]:
        now = time.time()
        filters = [InboxItem.owner == owner]
        if pending_umo is not None:
            filters.extend([InboxItem.umo == pending_umo, InboxItem.kind == "task"])
        async with self.db.get_db() as session, session.begin():
            due = (
                *filters,
                InboxItem.status == "waiting",
                col(InboxItem.follow_up) <= now,
            )
            if await session.scalar(select(InboxItem.id).where(*due).limit(1)):
                await session.execute(
                    update(InboxItem)
                    .where(*due)
                    .values(
                        status="needs_you",
                        follow_up=None,
                        updated=now,
                        version=InboxItem.version + 1,
                    )
                )
            items = (
                select(InboxItem)
                .where(*filters)
                .order_by(desc(InboxItem.updated), desc(InboxItem.id))
            )
            if pending_umo is not None:
                rows = await session.scalars(
                    items.where(InboxItem.status == "needs_you")
                )
                return [row for row in rows if row.delivery is None]
            active = col(InboxItem.status).in_((*OPEN, "unknown"))
            return [
                *await session.scalars(items.where(active)),
                *await session.scalars(items.where(~active).limit(closed_limit)),
            ]

    async def get(self, owner: str, item_id: str, version: int) -> InboxItem:
        async with self.db.get_db() as session:
            row = await session.get(InboxItem, item_id)
            if not row or row.owner != owner or row.version != version:
                raise ItemConflict
            return row

    async def append_exchange(
        self,
        scope: ActionScope,
        parts: list[dict],
        reply: list[dict],
        result: tuple[InboxItem, InboxReport] | None,
        *,
        answered_at: float,
    ) -> None:
        """Store a private card answer and its result together, without a replayable turn."""
        from astrbot.core.platform.message_session import (
            build_thread_unified_msg_origin,
            build_webchat_unified_msg_origin,
        )

        async with self.db.get_db() as session, session.begin():
            chat = await session.scalar(
                select(PlatformSession).where(
                    PlatformSession.session_id == scope.session_id
                )
            )
            if (
                chat is None
                or build_webchat_unified_msg_origin(chat) != scope.policy_key
            ):
                raise ItemConflict
            platform, target = chat.platform_id, scope.session_id
            if scope.parent_umo:
                platform, target = "webchat_thread", scope.umo.rpartition("!")[2]
                thread = await session.scalar(
                    select(WebChatThread).where(
                        WebChatThread.thread_id == target,
                        WebChatThread.parent_session_id == chat.session_id,
                        WebChatThread.creator == chat.creator,
                    )
                )
                if (
                    not thread
                    or build_thread_unified_msg_origin(chat.creator, target)
                    != scope.umo
                ):
                    raise ItemConflict
            scope.check()
            if result:
                item, fields = result
                if (
                    item.owner != scope.owner
                    or item.umo != scope.umo
                    or item.kind != "task"
                    or item.delivery is not None
                    or item.status != "working"
                ):
                    raise ItemConflict
                await self._change(session, item, **fields, answer=None)
            # Order pairs by answer time even when a later turn finishes first.
            created_at = datetime.fromtimestamp(answered_at, UTC)

            def history(
                role: str, sender: str, message: list[dict]
            ) -> PlatformMessageHistory:
                return PlatformMessageHistory(
                    created_at=created_at,
                    platform_id=platform,
                    user_id=target,
                    content={"type": role, "message": message},
                    sender_id=sender,
                    sender_name=sender,
                )

            response = history("bot", "bot", reply)
            session.add_all([history("user", chat.creator, parts), response])
            views = [part["id"] for part in reply if part["type"] == "view"]
            if views:
                await session.flush()
                await session.execute(
                    update(InteractiveViewRecord)
                    .where(
                        col(InteractiveViewRecord.id).in_(views),
                        col(InteractiveViewRecord.message_id).is_(None),
                        InteractiveViewRecord.owner == chat.creator,
                        InteractiveViewRecord.platform_id == "webchat",
                        InteractiveViewRecord.session_id == target,
                        InteractiveViewRecord.history_platform_id == platform,
                    )
                    .values(message_id=str(response.id))
                )

    async def create(self, item: InboxItem) -> None:
        async with self.db.get_db() as session, session.begin():
            session.add(item)

    async def change(self, item: InboxItem, **fields: object) -> InboxItem:
        """Compare and swap the exact revision shown to the owner or bot."""
        async with self.db.get_db() as session, session.begin():
            return await self._change(session, item, **fields)

    async def _change(
        self, session: AsyncSession, item: InboxItem, **fields: object
    ) -> InboxItem:
        row = await session.scalar(
            update(InboxItem)
            .where(
                InboxItem.owner == item.owner,
                InboxItem.id == item.id,
                InboxItem.version == item.version,
                InboxItem.status == item.status,
            )
            .values(**fields, updated=time.time(), version=item.version + 1)
            .returning(InboxItem)
        )
        if row is None:
            raise ItemConflict
        return row
