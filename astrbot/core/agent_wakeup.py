"""Submit a programmatic main-agent input through the normal event queue."""

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from astrbot.core.attention import ActionDenied, InboxExchange
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent, WakeupSource
from astrbot.core.platform.astrbot_message import MessageMember
from astrbot.core.platform.message_session import (
    MessageSession,
    build_webchat_unified_msg_origin,
)
from astrbot.core.star.context import Context
from astrbot.core.umo_alias import is_local_chat_umo

if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.attention import ActionScope
    from astrbot.core.cron.execution import CronExecution
    from astrbot.core.db.po import InboxItem
    from astrbot.core.platform.astr_message_event import AstrMessageEvent


async def wake_main_agent(
    ctx: Context,
    *,
    umo: str,
    user_prompt: str,
    source: WakeupSource,
    source_id: str | None = None,
    role: str = "member",
    stop_signal: asyncio.Event | None = None,
    agent_session: "AgentSessionRef | None" = None,
    tool_result: "tuple[str, CallToolResult] | None" = None,
    source_event: "AstrMessageEvent | None" = None,
    action_scope: "ActionScope | None" = None,
    working_item: "InboxItem | None" = None,
    owner_username: str | None = None,
    attachments: list[dict] | None = None,
    cron_execution: "CronExecution | None" = None,
) -> None:
    """Queue a triggered turn. Tracked schedules wait for the pipeline receipt.

    Args:
        ctx: Session configuration and agent services.
        umo: UMO whose current conversation supplies the existing context.
        user_prompt: Trigger instructions and data, exclusively for this user turn.
        source: Trigger mechanism, independent of the target session's platform.
        source_id: Cron job ID, background task ID, or invoking plugin ID.
        role: Initiating caller's resolved permission role.
        stop_signal: Optional cancellation signal shared with a background task.
        agent_session: Original runtime conversation when selection must not drift.
        tool_result: Tool name and typed output, kept separate from trigger instructions.
        source_event: Original caller identity and restrictions for background work.
        action_scope: Host-bound account and permission limit for a scheduled turn or inbox answer.
        working_item: Claimed inbox item whose progress belongs to this turn.
        owner_username: Verified dashboard sender for a local task answer.
        attachments: Already resolved chat attachments for the new input.
        cron_execution: Host-owned execution record for a due schedule.

    Raises:
        ValueError: If the source or target session is invalid,
            or the target platform adapter is unavailable.
    """
    if stop_signal is not None and stop_signal.is_set():
        return
    session = MessageSession.from_str(umo)
    platform = ctx.get_platform_inst(session.platform_id)
    metadata = platform.meta() if platform else None
    local_answer = (
        source == "inbox"
        and working_item is not None
        and action_scope is not None
        and is_local_chat_umo(umo)
    )
    if (
        metadata is None
        and local_answer
        and any(
            bot.get("id") == session.platform_id and bot.get("enable") is False
            for bot in ctx.get_config().get("platform", [])
            if isinstance(bot, dict)
        )
    ):
        # A disabled connector's private ChatUI conversation still runs on WebChat.
        chat = await ctx.get_db().get_platform_session_by_id(action_scope.session_id)
        action_scope.check()
        if (
            chat
            and action_scope.login
            and build_webchat_unified_msg_origin(chat) == action_scope.umo == umo
            and (webchat := ctx.get_platform_inst("webchat"))
        ):
            metadata = replace(
                webchat.meta(), id=session.platform_id, support_proactive_message=False
            )
    if metadata is None:
        if cron_execution is not None:
            cron_execution.run.status, cron_execution.run.reason = "failed", "target"
            return
        raise ValueError(
            f"Platform adapter {session.platform_id!r} not found for wakeup UMO {umo!r}."
        )
    event = AgentWakeupEvent(
        context=ctx,
        session=session,
        platform_meta=metadata,
        prompt=user_prompt,
        source=source,
        source_id=source_id,
        role=role,
        agent_session=agent_session,
        tool_result=tool_result,
        source_event=source_event,
    )
    if cron_execution is not None:
        run = cron_execution.run
        if source != "cron" or run.job_id != source_id or run.session != umo:
            raise ValueError("Scheduled turn does not match the run.")
        if action_scope:
            if action_scope.owner != run.owner or action_scope.umo != umo:
                raise ActionDenied("Scheduled turn does not match its owner.")
            action_scope = replace(action_scope, cron_run_id=run.id)
        prepare = getattr(type(platform), "prepare_scheduled_wakeup", None)
        if cron_execution.platform and (
            not prepare or cron_execution.platform["name"] != event.get_platform_name()
        ):
            run.status, run.reason = "failed", "target"
            return
        if prepare:
            await platform.prepare_scheduled_wakeup(event, action_scope, cron_execution)
            if run.status != "running":
                return
        event.set_extra("cron_execution", cron_execution)
        receipt = event.request_processing_receipt()
    if action_scope:
        event.set_extra("action_scope", action_scope)
    if stop_signal is not None:
        event.set_extra("_background_stop_signal", stop_signal)
    if attachments:
        from astrbot.core.platform.sources.webchat.message_parts_helper import (
            webchat_message_parts_to_message_chain,
        )

        event.message_obj.message.extend(
            webchat_message_parts_to_message_chain(attachments, strict=True).chain
        )
    if local_answer:
        from astrbot.core.platform.sources.webchat.message_parts_helper import (
            strip_message_parts_path_fields,
        )

        if owner_username:
            event.message_obj.sender = MessageMember(owner_username, owner_username)
        event.platform_meta = replace(metadata, support_ui_interaction=True)
        event.set_extra("view_platform_id", "webchat")
        event.set_extra(
            "view_session_id",
            umo.rpartition("!")[2]
            if action_scope.parent_umo
            else action_scope.session_id,
        )
        event.set_extra(
            "view_history_platform_id",
            "webchat_thread" if action_scope.parent_umo else session.platform_id,
        )
        parts = strip_message_parts_path_fields(attachments or [])
        if working_item.answer:
            parts.insert(0, {"type": "plain", "text": working_item.answer})
        event.set_extra("inbox_exchange", InboxExchange(parts))
    await ctx.get_event_queue().put(event)
    if working_item is not None:
        ctx.attention.track_work(event, working_item)
    if cron_execution is not None:
        await receipt
        cron_execution.settle(event)
