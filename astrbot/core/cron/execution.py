"""Collect observable results from one scheduled agent turn."""

from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

from astrbot.core.agent.events import ToolFinished, ToolRejected, TurnStatus
from astrbot.core.db.po import CronRun


class TaskSchedule(TypedDict):
    """Timing and optional owner-requested changes passed to the session adapter."""

    value: str | None
    timezone: str | None
    from_form: bool
    previous: NotRequired[dict[str, str | None]]
    change_request: NotRequired[str]


class ScheduledPlatform(TypedDict):
    """The adapter owns its private data and must match the saved platform name."""

    name: str
    data: dict[str, object]


@dataclass
class CronExecution:
    run: CronRun
    instruction: str = field(default="", repr=False)
    expected_delivery: str = ""
    tool_completed: bool = False
    failed_tools: set[str] = field(default_factory=set)
    platform: ScheduledPlatform | None = field(default=None, repr=False)
    send_tools: set[str] = field(default_factory=lambda: {"send_message_to_user"})
    require_message_id: bool = False

    def observe_tool(
        self, name: str, result: ToolFinished | ToolRejected, text: str
    ) -> None:
        if name in self.send_tools and not self.expected_delivery:
            self.expected_delivery = "message"
        detail = result.structured_result if isinstance(result, ToolFinished) else None
        if isinstance(detail, dict) and detail.get("delivery") == "unknown":
            self.run.status, self.run.reason = "unknown", "unconfirmed"
        elif (
            isinstance(result, ToolRejected)
            or result.status != TurnStatus.COMPLETED
            or result.exit_code not in (None, 0)
            or text.lstrip().lower().startswith(("error:", "error "))
        ):
            self.failed_tools.add(name)
        else:
            self.failed_tools.discard(name)
            self.tool_completed = True

    def settle(self, event) -> None:
        """A queue acknowledgement or a model's final text is not delivery evidence."""
        run = self.run
        if run.status != "running":
            return
        delivered = run.message_id if self.require_message_id else event._has_send_oper
        required = self.expected_delivery
        if event.get_extra("agent_failed") or event.get_extra(
            "_third_party_runner_error"
        ):
            run.status, run.reason = "failed", "agent"
        elif (self.failed_tools & self.send_tools) and not delivered:
            run.status, run.reason = "failed", "delivery"
        elif self.failed_tools - self.send_tools:
            run.status, run.reason = "failed", "tool"
        elif run.item_id:
            run.status = "waiting"
            if required and not delivered:
                run.reason = "no_delivery"
        elif required and not delivered:
            run.status, run.reason = "failed", "no_delivery"
        elif self.expected_delivery == "mention_all" and not run.mention_all:
            run.status, run.reason = "failed", "mention"
        elif self.tool_completed or delivered:
            run.status = "completed"
        else:
            run.status, run.reason = "failed", "no_action"
