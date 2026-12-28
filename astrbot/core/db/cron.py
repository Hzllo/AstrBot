"""Execution history independent of editable schedules."""

import time
from typing import TYPE_CHECKING

from sqlmodel import col, delete, desc, select, update

from .po import CronJob, CronRun, InboxItem

if TYPE_CHECKING:
    from . import BaseDatabase


class CronRunStore:
    def __init__(self, db: "BaseDatabase") -> None:
        self.db = db

    async def recover(self) -> None:
        # After a restart the old execution may already have delivered a message.
        async with self.db.get_db() as session, session.begin():
            await session.execute(
                update(CronRun)
                .where(CronRun.status == "running")
                .values(status="unknown", reason="interrupted", finished_at=time.time())
            )

    async def begin(self, run: CronRun, *, consume: CronJob | None) -> bool:
        """Retire a due one-shot and create its record in the same transaction."""
        async with self.db.get_db() as session, session.begin():
            if consume:
                deleted = await session.execute(
                    delete(CronJob).where(
                        CronJob.job_id == run.job_id,
                        CronJob.payload == consume.payload,
                        CronJob.timezone == consume.timezone,
                        col(CronJob.enabled).is_(True),
                        col(CronJob.run_once).is_(True),
                    )
                )
                if not deleted.rowcount:
                    return False
            session.add(run)
        return True

    async def finish(self, run: CronRun) -> None:
        if run.status != "waiting":
            run.finished_at = time.time()
        async with self.db.get_db() as session, session.begin():
            session.add(run)

    async def list_runs(
        self, owner: str, *, before: int | None, limit: int
    ) -> list[CronRun]:
        statement = (
            select(CronRun, InboxItem.status, InboxItem.updated)
            .outerjoin(
                InboxItem,
                (CronRun.item_id == InboxItem.id) & (CronRun.owner == InboxItem.owner),
            )
            .where(col(CronRun.owner).in_({"", owner}))
            .order_by(desc(CronRun.id))
            .limit(limit)
        )
        if before is not None:
            statement = statement.where(col(CronRun.id) < before)
        async with self.db.get_db() as session:
            rows = (await session.execute(statement)).all()
            runs = []
            for run, decision, updated in rows:
                if run.status == "waiting":
                    # Closing a question cannot confirm a separate delivery.
                    run.status = {
                        "needs_you": "waiting",
                        "working": "running",
                        "waiting": "running",
                        "done": "unknown" if run.reason else "completed",
                        "canceled": "failed",
                        "failed": "failed",
                    }.get(decision, "unknown")
                    if run.status not in ("running", "waiting"):
                        run.finished_at = updated
                    run.reason = (
                        "decision" if run.status in ("failed", "unknown") else ""
                    )
                runs.append(run)
            return runs
