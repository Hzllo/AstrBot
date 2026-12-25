"""Account-scoped storage for independent reminders, inbox items and permissions."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import col, desc, select, update

from .po import InboxItem, SessionPermission, TodayReminder

if TYPE_CHECKING:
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
                    col(InboxItem.request_key).is_not(None),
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

    async def inbox(self, owner: str, *, closed_limit: int = 40) -> list[InboxItem]:
        now = time.time()
        async with self.db.get_db() as session, session.begin():
            due = (
                InboxItem.owner == owner,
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
                .where(InboxItem.owner == owner)
                .order_by(desc(InboxItem.updated), desc(InboxItem.id))
            )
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

    async def create(self, item: InboxItem) -> None:
        async with self.db.get_db() as session, session.begin():
            session.add(item)

    async def change(self, item: InboxItem, **fields: object) -> InboxItem:
        """Compare and swap the exact revision shown to the owner or bot."""
        async with self.db.get_db() as session, session.begin():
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
