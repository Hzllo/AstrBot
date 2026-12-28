import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from astrbot import logger
from astrbot.core.attention import ActionDenied, stricter
from astrbot.core.cron.execution import CronExecution, TaskSchedule
from astrbot.core.db import BaseDatabase
from astrbot.core.db.cron import CronRunStore
from astrbot.core.db.po import CronJob, CronRun

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


_CRONTAB_WEEKDAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_CRONTAB_WEEKDAY_PATTERN = re.compile(r"^(?:(\*)|(\d+)(?:-(\d+))?)(?:/(\d+))?$")


PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT = (
    "<system_reminder>\n"
    "# CRON JOB CONTEXT\n"
    "The following object describes the scheduled task that triggered you:\n"
    "{cron_job}\n\n"
    "You are now responding to a scheduled task. "
    "Do not greet the user or ask questions unless strictly necessary. "
    "Use the existing conversation and available tools to execute the action now. "
    "A reminder addressed to others requires sending to those recipients. "
    "Use add_today_reminder only for the owner's own to-do, and report_bot_item only "
    "for a decision that needs the owner. Do not recreate this schedule. "
    "Do not substitute an inbox item or a private reminder for an external action. "
    "If contacting the user, explain why and refer to the task naturally. "
    "Proceed according to your system instructions. "
    "Output using same language as previous conversation. "
    "You can use `send_message_to_user` to send images, files, and other generated artifacts. "
    "Use the target platform's verified send tool for delivery. "
    "Keep execution details, private instructions and receipts out of external messages. "
    "Never repeat an unconfirmed send or switch channels. "
    'When finished, respond only with "Task complete".'
    "\n</system_reminder>"
)


def _normalize_crontab_day_of_week(day_of_week: str) -> str:
    """Normalize standard crontab weekdays for APScheduler.

    APScheduler treats numeric weekdays as Monday=0, while standard crontab and
    AstrBot's WebUI use Sunday=0/7. Numeric weekday fields are expanded to
    weekday names so the scheduled day remains unambiguous.

    Args:
        day_of_week: The day-of-week field from a five-part crontab expression.

    Returns:
        A day-of-week field compatible with APScheduler.

    Raises:
        ValueError: If a numeric weekday value or step is outside the supported
            crontab range.
    """
    normalized_parts: list[str] = []
    for raw_part in day_of_week.split(","):
        part = raw_part.strip().lower()
        match = _CRONTAB_WEEKDAY_PATTERN.fullmatch(part)
        if not match:
            normalized_parts.append(part)
            continue

        wildcard, start_text, end_text, step_text = match.groups()
        step = int(step_text or "1")
        if step < 1:
            raise ValueError("day_of_week step must be greater than 0")

        if wildcard:
            if step == 1:
                normalized_parts.append("*")
                continue
            values = range(0, 7, step)
        else:
            start = int(start_text)
            end = int(end_text) if end_text is not None else None
            if start < 0 or start > 7 or (end is not None and (end < 0 or end > 7)):
                raise ValueError("day_of_week values must be between 0 and 7")
            if end is not None and start > end:
                raise ValueError("day_of_week range start must not exceed end")
            if end is None:
                end = 7 if step_text else start
            values = range(start, end + 1, step)

        weekdays: list[int] = []
        for value in values:
            weekday = 0 if value == 7 else value
            if weekday not in weekdays:
                weekdays.append(weekday)

        if len(weekdays) == 7:
            normalized_parts.append("*")
        else:
            normalized_parts.extend(_CRONTAB_WEEKDAY_NAMES[value] for value in weekdays)

    return ",".join(normalized_parts)


def _task_instruction(payload: dict) -> str:
    """Only an owner-bound form supplies its note directly. Chat notes are model output."""
    if payload.get("origin") == "api" and payload.get("_action_scope"):
        return payload.get("note") or ""
    return payload.get("_owner_instruction") or ""


class CronJobSchedulingError(Exception):
    """Raised when a cron job fails to be scheduled."""

    pass


class CronJobManager:
    """Central scheduler for BasicCronJob and ActiveAgentCronJob."""

    def __init__(self, db: BaseDatabase) -> None:
        self.db = db
        self.history = CronRunStore(db)
        self.scheduler = AsyncIOScheduler()
        self.scheduler.add_listener(self._missed, EVENT_JOB_MISSED)
        self._missed_tasks: set[asyncio.Task] = set()
        self._basic_handlers: dict[str, Callable[..., Any]] = {}
        self._lock = asyncio.Lock()
        self._started = False
        # The scheduler may start early via _schedule_job; track DB sync separately.
        self._db_synced = False
        self._running_tasks: dict[str, set[asyncio.Task]] = {}
        # Ref-counted deletion markers. A run must not register after deletion
        # has started, and nested/concurrent deletes must not clear the marker
        # before the last deletion finishes.
        self._deleting_jobs: dict[str, int] = {}

    async def start(self, ctx: "Context") -> None:
        self.ctx: Context = ctx  # star context
        async with self._lock:
            if self._db_synced:
                return
            if not self._started:
                self.scheduler.start()
                self._started = True
            await self.history.recover()
            await self.sync_from_db()
            self._db_synced = True

    async def shutdown(self) -> None:
        async with self._lock:
            if not self._started:
                return
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)
            pending = {t for tasks in self._running_tasks.values() for t in tasks}
            pending.discard(asyncio.current_task())
            for task in pending:
                if not task.cancelling():
                    task.cancel()
            await asyncio.gather(*pending, *self._missed_tasks, return_exceptions=True)
            self._started = False
            self._db_synced = False

    def _missed(self, event: JobExecutionEvent) -> None:
        # APScheduler skips the callback entirely after the grace period.
        task = asyncio.create_task(
            self._run_job(event.job_id, event.scheduled_run_time, missed=True)
        )
        self._missed_tasks.add(task)
        task.add_done_callback(self._missed_done)

    def _missed_done(self, task: asyncio.Task) -> None:
        self._missed_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            logger.error(
                "Failed to record a missed cron execution: %s", type(error).__name__
            )

    async def _prepare_task(
        self,
        payload: dict,
        instruction: str,
        schedule: str | None,
        *,
        timezone: str | None,
        from_form: bool,
        previous: CronJob | None = None,
        change_request: str = "",
    ) -> dict:
        """Only the session's own adapter may bind an action to another of its sessions."""
        lookup = getattr(getattr(self, "ctx", None), "get_platform_inst", None)
        umo = str(payload.get("session") or "")
        platform_id = umo.partition(":")[0]
        platform = lookup(platform_id) if lookup and platform_id else None
        if not callable(getattr(type(platform), "prepare_scheduled_task", None)):
            if payload.get("_platform") or payload.get("_owner_instruction"):
                raise CronJobSchedulingError("CRON_TARGET_UNAVAILABLE")
            return payload
        if (
            payload.get("_platform")
            and payload["_platform"]["name"] != platform.meta().name
        ):
            raise CronJobSchedulingError("CRON_TARGET_UNAVAILABLE")
        try:
            binding = payload.get("_action_scope")
            if not binding or binding.get("umo") != umo or not instruction:
                raise ActionDenied("CRON_OWNER_INSTRUCTION_REQUIRED")
            attention = self.ctx.attention
            scope = attention.restore(binding)
            timing: TaskSchedule = {
                "value": schedule,
                "timezone": timezone,
                "from_form": from_form,
            }
            if previous is not None:
                if not from_form and not change_request:
                    raise ActionDenied("CRON_OWNER_INSTRUCTION_REQUIRED")
                timing["previous"] = {
                    "value": previous.payload.get("run_at")
                    if previous.run_once
                    else previous.cron_expression,
                    "timezone": previous.timezone,
                }
                timing["change_request"] = change_request
            target, data = await platform.prepare_scheduled_task(
                self.ctx,
                scope,
                instruction,
                payload["note"],
                timing,
                payload.get("expected_delivery"),
            )
            scope.check()
            if target.platform_id != platform_id:
                raise ActionDenied("CRON_FIXED_TARGET")
            if (
                previous is not None
                and previous.payload.get("_platform")
                and (
                    str(target) != previous.payload["session"]
                    or data != previous.payload["_platform"]["data"]
                )
            ):
                raise ActionDenied("CRON_FIXED_TARGET")
            payload = {
                **payload,
                "_platform": {"name": platform.meta().name, "data": data},
            }
            if payload.get("origin") != "api":
                payload["_owner_instruction"] = instruction
            if str(target) != umo:
                if payload.get("_source_scope"):
                    raise ActionDenied("CRON_FIXED_TARGET")
                payload["_source_scope"] = binding
                payload["session"] = str(target)
                payload["_action_scope"] = await attention.snapshot(
                    replace(scope, umo=str(target), session_id="", parent_umo="")
                )
            return payload
        except ActionDenied as exc:
            raise CronJobSchedulingError(str(exc)) from exc

    async def sync_from_db(self) -> None:
        jobs = await self.db.list_cron_jobs()
        for job in jobs:
            # Installed private schedules were never authorized to execute their notes.
            if job.retired:
                self._remove_scheduled(job.job_id)
                if job.enabled or job.status != "retired":
                    await self.db.update_cron_job(
                        job.job_id, enabled=False, status="retired", next_run_time=None
                    )
                continue
            if not job.enabled or not job.persistent:
                continue
            if job.job_type == "basic" and job.job_id not in self._basic_handlers:
                logger.warning(
                    "Skip scheduling basic cron job %s due to missing handler.",
                    job.job_id,
                )
                continue
            try:
                await self._schedule_job(job)
            except CronJobSchedulingError:
                continue  # Error already logged in _schedule_job

    async def add_basic_job(
        self,
        *,
        name: str,
        cron_expression: str,
        handler: Callable[..., Any | Awaitable[Any]],
        description: str | None = None,
        timezone: str | None = None,
        payload: dict | None = None,
        enabled: bool = True,
        persistent: bool = False,
    ) -> CronJob:
        job = await self.db.create_cron_job(
            name=name,
            job_type="basic",
            cron_expression=cron_expression,
            timezone=timezone,
            payload=payload or {},
            description=description,
            enabled=enabled,
            persistent=persistent,
        )
        self._basic_handlers[job.job_id] = handler
        if enabled:
            await self._schedule_job(job)
        return job

    async def register_basic_handler(
        self, job_id: str, handler: Callable[..., Any | Awaitable[Any]]
    ) -> bool:
        """Reattach the handler of a persistent basic job after a restart.

        Args:
            job_id: Stored basic job.
            handler: Callable receiving the job payload as keyword arguments.

        Returns:
            Whether the job still exists; it is scheduled again when enabled.
        """
        job = await self.db.get_cron_job(job_id)
        if not job or job.job_type != "basic":
            return False
        self._basic_handlers[job_id] = handler
        if job.enabled:
            try:
                await self._schedule_job(job)
            except CronJobSchedulingError:
                return False
        return True

    async def add_active_job(
        self,
        *,
        name: str,
        cron_expression: str | None,
        payload: dict,
        description: str | None = None,
        timezone: str | None = None,
        enabled: bool = True,
        persistent: bool = True,
        run_once: bool = False,
        run_at: datetime | None = None,
        owner_instruction: str = "",
    ) -> CronJob:
        if "reminder_title" in payload:
            raise CronJobSchedulingError("Private reminder schedules are retired.")
        # If run_once with run_at, store run_at in payload for later reference.
        if run_once and run_at:
            payload = {**payload, "run_at": run_at.isoformat()}
        payload = await self._prepare_task(
            payload,
            owner_instruction,
            payload.get("run_at") if run_once else cron_expression,
            timezone=timezone,
            from_form=payload.get("origin") == "api",
        )
        job = await self.db.create_cron_job(
            name=name,
            job_type="active_agent",
            cron_expression=cron_expression,
            timezone=timezone,
            payload=payload,
            description=description,
            enabled=enabled,
            persistent=persistent,
            run_once=run_once,
        )
        if enabled:
            await self._schedule_job(job)
        return job

    async def update_job(
        self,
        job_id: str,
        *,
        from_form: bool = False,
        owner_instruction: str = "",
        **kwargs,
    ) -> CronJob | None:
        current_job = await self.db.get_cron_job(job_id)
        if not current_job:
            return None
        candidate = current_job.model_copy(update=kwargs)
        if current_job.retired or candidate.retired:
            raise CronJobSchedulingError(
                "Recreate this retired schedule with a target."
            )
        confirming = current_job.status == "needs_confirmation"
        if confirming and (
            not from_form or candidate.status != "scheduled" or not candidate.enabled
        ):
            raise CronJobSchedulingError("CRON_CONFIRMATION_REQUIRED")
        if candidate.enabled:
            # Invalid edits must not overwrite the durable job or remove its
            # working schedule. Disabled legacy jobs can still be corrected.
            trigger = self._build_trigger(candidate)
            if (
                confirming
                and isinstance(trigger, DateTrigger)
                and trigger.run_date <= datetime.now(UTC)
            ):
                raise CronJobSchedulingError("CRON_FUTURE_TIME_REQUIRED")
        action_changed = confirming or any(
            candidate.payload.get(key) != current_job.payload.get(key)
            for key in ("note", "session", "_owner_instruction")
        )
        timing_changed = (
            candidate.run_once != current_job.run_once
            or candidate.cron_expression != current_job.cron_expression
            or candidate.timezone != current_job.timezone
            or candidate.payload.get("run_at") != current_job.payload.get("run_at")
        )
        if candidate.job_type == "active_agent" and (action_changed or timing_changed):
            payload = candidate.payload
            kwargs["payload"] = await self._prepare_task(
                payload,
                _task_instruction(payload),
                payload.get("run_at")
                if candidate.run_once
                else candidate.cron_expression,
                timezone=candidate.timezone,
                from_form=from_form,
                previous=None if action_changed else current_job,
                change_request=owner_instruction,
            )
        job = await self.db.update_cron_job(job_id, **kwargs)
        if not job:
            return None
        self._remove_scheduled(job_id)
        if job.enabled:
            await self._schedule_job(job)
        return job

    async def delete_job(self, job_id: str) -> None:
        """Remove a schedule and drain its active runs before deleting its row.

        Runs that have already started are cancelled and drained. Runs that
        start after deletion begins return without executing.

        Args:
            job_id: Job to delete, including any currently executing run.
        """
        self._deleting_jobs[job_id] = self._deleting_jobs.get(job_id, 0) + 1
        try:
            self._remove_scheduled(job_id)
            self._basic_handlers.pop(job_id, None)
            tasks = [
                task
                for task in self._running_tasks.get(job_id, set())
                if task is not asyncio.current_task() and not task.done()
            ]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.db.delete_cron_job(job_id)
        finally:
            remaining = self._deleting_jobs.get(job_id, 0) - 1
            if remaining > 0:
                self._deleting_jobs[job_id] = remaining
            else:
                self._deleting_jobs.pop(job_id, None)

    async def list_jobs(self, job_type: str | None = None) -> list[CronJob]:
        return await self.db.list_cron_jobs(job_type)

    def _remove_scheduled(self, job_id: str) -> None:
        if self.scheduler.get_job(job_id):
            self.scheduler.remove_job(job_id)

    def _build_trigger(self, job: CronJob) -> CronTrigger | DateTrigger:
        """Validate a job's timing without modifying stored or scheduled jobs.

        Args:
            job: Candidate job definition, including one-shot payload fields.

        Returns:
            A trigger using the same timezone and weekday rules as scheduling.

        Raises:
            CronJobSchedulingError: If the schedule cannot be parsed.
        """
        try:
            tzinfo = None
            if job.timezone:
                try:
                    tzinfo = ZoneInfo(job.timezone)
                except Exception:
                    logger.warning(
                        "Invalid timezone %s for cron job %s, fallback to system.",
                        job.timezone,
                        job.job_id,
                    )
            if job.run_once:
                run_at_str = None
                if isinstance(job.payload, dict):
                    run_at_str = job.payload.get("run_at")
                run_at_str = run_at_str or job.cron_expression
                if not run_at_str:
                    raise ValueError("run_once job missing run_at timestamp")
                run_at = datetime.fromisoformat(run_at_str)
                if run_at.tzinfo is None and tzinfo is not None:
                    run_at = run_at.replace(tzinfo=tzinfo)
                trigger = DateTrigger(run_date=run_at, timezone=tzinfo)
            else:
                if not job.cron_expression:
                    raise ValueError("recurring job missing cron_expression")
                minute, hour, day, month, day_of_week = job.cron_expression.split()
                normalized_cron_expression = " ".join(
                    [
                        minute,
                        hour,
                        day,
                        month,
                        _normalize_crontab_day_of_week(day_of_week),
                    ]
                )
                trigger = CronTrigger.from_crontab(
                    normalized_cron_expression, timezone=tzinfo
                )
            return trigger
        except (ValueError, TypeError) as e:
            logger.exception("Failed to build trigger for cron job %s", job.job_id)
            raise CronJobSchedulingError(str(e)) from e

    async def _schedule_job(self, job: CronJob) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        try:
            trigger = self._build_trigger(job)
            self.scheduler.add_job(
                self._run_job,
                id=job.job_id,
                trigger=trigger,
                args=[
                    job.job_id,
                    trigger.run_date if isinstance(trigger, DateTrigger) else None,
                ],
                replace_existing=True,
                misfire_grace_time=300,
            )
            job.next_run_time = self._get_next_run_time(job.job_id)
            await self.db.update_cron_job(job.job_id, next_run_time=job.next_run_time)
        except (ValueError, TypeError) as e:
            logger.exception("Failed to schedule cron job %s", job.job_id)
            raise CronJobSchedulingError(str(e)) from e

    def _get_next_run_time(self, job_id: str):
        aps_job = self.scheduler.get_job(job_id)
        if not aps_job or aps_job.next_run_time is None:
            return None
        return aps_job.next_run_time.astimezone(UTC)

    def get_next_run_time(self, job_id: str) -> datetime | None:
        """Read the live next-run time straight from the scheduler.

        Args:
            job_id: The scheduled job's ID.

        Returns:
            The job's next scheduled run time in UTC, or None if the job
            is not currently scheduled.
        """
        return self._get_next_run_time(job_id)

    async def run_job_now(self, job_id: str) -> None:
        await self._run_job(job_id, ignore_enabled=True, delete_run_once=False)

    async def _run_job(
        self,
        job_id: str,
        scheduled_for: datetime | None = None,
        *,
        ignore_enabled: bool = False,
        delete_run_once: bool = True,
        missed: bool = False,
    ) -> None:
        task = asyncio.current_task()
        if task is None or job_id in self._deleting_jobs:
            return
        # Register before the first await so delete_job always snapshots a run
        # that has passed the deletion-marker check.
        self._running_tasks.setdefault(job_id, set()).add(task)
        try:
            job = await self.db.get_cron_job(job_id)
            if (
                not job
                or job.retired
                or job.status == "needs_confirmation"
                or (not job.enabled and not ignore_enabled)
            ):
                return
            # An old callback may have been queued before the owner rescheduled it.
            if scheduled_for and (job.run_once or not missed):
                trigger = self._build_trigger(job)
                if (
                    not isinstance(trigger, DateTrigger)
                    or trigger.run_date != scheduled_for
                ):
                    return
            start_time = datetime.now(UTC)
            payload = job.payload or {}
            run = CronRun(
                job_id=job_id,
                owner=(payload.get("_action_scope") or {}).get("owner", ""),
                name=job.name,
                session=str(payload.get("session") or "").strip(),
                started_at=start_time.timestamp(),
            )
            consume = job if job.run_once and delete_run_once else None
            if not await self.history.begin(run, consume=consume):
                return
            try:
                if consume:
                    self._remove_scheduled(job_id)
                else:
                    await self.db.update_cron_job(
                        job_id,
                        status="running",
                        last_run_at=start_time,
                        last_error=None,
                    )
                if missed:
                    run.status, run.reason = "failed", "missed"
                elif job.job_type == "basic":
                    await self._run_basic_job(job)
                    run.status = "completed"
                elif job.job_type == "active_agent":
                    await self._run_active_agent_job(job, start_time, run)
                else:
                    raise ValueError("Unknown cron job type.")
            except asyncio.CancelledError:
                run.status, run.reason = "unknown", "interrupted"
                raise
            except ActionDenied:
                run.status, run.reason = "failed", "permission"
            except Exception as exc:
                if run.status != "unknown":
                    run.status = "failed"
                    run.reason = "script" if job.job_type == "basic" else "agent"
                logger.error(
                    "Cron execution failed job_id=%s error_type=%s",
                    job_id,
                    type(exc).__name__,
                )
            finally:
                await self.history.finish(run)
                if not consume:
                    await self.db.update_cron_job(
                        job_id,
                        status=run.status,
                        last_run_at=start_time,
                        last_error=run.reason
                        if run.status in ("failed", "unknown")
                        else None,
                        next_run_time=self._get_next_run_time(job_id),
                    )
        finally:
            running = self._running_tasks.get(job_id)
            if running is not None:
                running.discard(task)
                if not running:
                    del self._running_tasks[job_id]

    async def _run_basic_job(self, job: CronJob) -> None:
        handler = self._basic_handlers.get(job.job_id)
        if not handler:
            raise RuntimeError(f"Basic cron job handler not found for {job.job_id}")
        payload = job.payload or {}
        result = handler(**payload) if payload else handler()
        if asyncio.iscoroutine(result):
            await result

    async def _run_active_agent_job(
        self, job: CronJob, start_time: datetime, run: CronRun
    ) -> None:
        payload = job.payload or {}
        umo = str(payload.get("session") or "").strip()
        if not umo:
            raise ValueError(f"Cron job {job.job_id!r} has no target UMO.")
        note = payload.get("note") or job.description or job.name

        cron_job = {
            "id": job.job_id,
            "name": job.name,
            "type": job.job_type,
            "run_once": job.run_once,
            "description": job.description,
            "note": note,
            "run_started_at": start_time.isoformat(),
            "run_at": (
                job.payload.get("run_at") if isinstance(job.payload, dict) else None
            ),
            "session": umo,
            "expected_delivery": payload.get("expected_delivery"),
        }

        if original := payload.get("_owner_instruction"):
            cron_job["original_request"] = original
        from astrbot.core.agent_wakeup import wake_main_agent

        scope = None
        if binding := payload.get("_action_scope"):
            try:
                scope = self.ctx.attention.restore(binding)
                if source := payload.get("_source_scope"):
                    original = self.ctx.attention.restore(source)
                    if (
                        original.owner != scope.owner
                        or original.umo.partition(":")[0] != umo.partition(":")[0]
                    ):
                        raise ActionDenied("The source account changed.")
                    current = await self.ctx.attention.snapshot(original)
                    scope = replace(
                        scope, limit=stricter(scope.limit, current["limit"])
                    )
            except (ActionDenied, KeyError, ValueError):
                run.status, run.reason = "failed", "account"
                return
            if scope.umo != umo:
                run.status, run.reason = "failed", "target"
                return
        cfg = self.ctx.get_config(umo=umo)
        role = (
            "admin"
            if (
                payload.get("allow_admin_role") is not False
                and (
                    payload.get("origin", "tool") == "api"
                    or payload.get("sender_id") in (cfg.get("admins_id") or [])
                )
            )
            else "member"
        )
        await wake_main_agent(
            self.ctx,
            umo=umo,
            source="cron",
            source_id=job.job_id,
            action_scope=scope,
            cron_execution=CronExecution(
                run=run,
                instruction=_task_instruction(payload),
                expected_delivery=payload.get("expected_delivery", ""),
                platform=payload.get("_platform"),
            ),
            user_prompt=PROACTIVE_AGENT_CRON_WOKE_USER_PROMPT.format(
                cron_job=json.dumps(cron_job, ensure_ascii=False)
            ),
            role=role,
        )


__all__ = ["CronJobManager"]
