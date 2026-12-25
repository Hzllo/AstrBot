"""Private, account-bound tools. Only the owner's UI can acknowledge or decide."""

import json
from datetime import datetime

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.attention import ActionDenied, ActionScope
from astrbot.core.db.attention import ItemConflict


def _scope(event: AstrMessageEvent) -> ActionScope:
    scope = event.get_extra("action_scope")
    if not isinstance(scope, ActionScope):
        raise ActionDenied("No signed-in owner for this source.")
    scope.check()
    return scope


class Main(star.Star):
    @filter.llm_tool(name="add_today_reminder")
    async def add_today_reminder(
        self, event: AstrMessageEvent, title: str, content: str
    ) -> str:
        """Add a private Today reminder for the owner to acknowledge, with no other action.
        Use for a requested reminder or a useful suggestion for today based on the conversation.
        For “今日提醒我吃饭” use title “记得吃饭” and content “今日记得吃饭”. Use the owner's language.
        Do not ask for confirmation, track completion or also create an inbox item. For a specified
        future time, use future_task with reminder_title instead. Never include credentials.

        Args:
            title(string): Short heading, at most 120 characters.
            content(string): What to remember today, at most 2000 characters.
        """
        try:
            await self.context.attention.add_reminder(
                _scope(event), title, content, str(event.message_obj.message_id)
            )
        except (ActionDenied, ValueError) as exc:
            if report := event.get_extra("report_tool_error"):
                report(str(exc))
            return f"error: {exc}"
        return "Added to today's reminders."

    @filter.llm_tool(name="report_bot_item")
    async def report_bot_item(
        self,
        event: AstrMessageEvent,
        title: str,
        content: str,
        status: str,
        item_id: str = "",
        version: int = 0,
        follow_up: str = "",
        suggestions: list[str] | None = None,
    ) -> str:
        """Report real delegated work to the owner's inbox, one item per decision or outcome.
        Use needs_you for a concrete question that blocks work. Suggest brief, relevant replies
        when real options exist. The owner can also type their own reply. Wait for the answer.
        Describe the business decision in plain language. Keep tool names and JSON out of the card.
        Use working for progress, waiting for an external result, done only on evidence of
        completion, or canceled. Update the same item using the returned ID and version.
        Never use for simple reminders, greetings, credentials or tool authorization.
        An owner answer is not permission to send a message.

        Args:
            title(string): Brief action or outcome in the owner's language.
            content(string): Question or concise progress and evidence. No secrets.
            status(string): needs_you, working, waiting, done or canceled.
            item_id(string): Previous item ID when updating. Empty for new items.
            version(number): Latest returned version when updating, 0 when creating.
            follow_up(string): Optional future ISO timestamp with offset for waiting items.
            suggestions(array[string]): Up to four distinct replies in the owner's language, each at most 80 characters. Only for needs_you. Do not include a custom reply option.
        """
        try:
            scope = _scope(event)
            if (
                not scope.session_id
                and event.get_platform_name() == "haulbot_workbench"
            ):
                return "error: a bot item needs a conversation."
            when = datetime.fromisoformat(follow_up) if follow_up else None
            if when and when.tzinfo is None:
                return "error: follow_up requires a timezone offset."
            item = await self.context.attention.report(
                scope,
                title=title,
                content=content,
                status=status,
                item_id=item_id,
                version=version,
                follow_up=when.timestamp() if when else None,
                suggestions=suggestions,
            )
        except ItemConflict:
            return (
                "error: this item has changed or cannot be updated. Do not recreate it."
            )
        except (ActionDenied, ValueError) as exc:
            return f"error: {exc}"
        return json.dumps(
            {"item_id": item.id, "version": item.version, "status": item.status}
        )
