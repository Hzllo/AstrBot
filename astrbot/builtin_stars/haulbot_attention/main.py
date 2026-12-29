"""Private, account-bound tools. Only the owner's UI can acknowledge or decide."""

import json
from datetime import datetime

from astrbot.api import star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.attention import (
    TASK_RESULTS,
    ActionDenied,
    ActionScope,
    checked_options,
    checked_report,
    checked_text,
)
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
        Today's reminders are for the owner only. A request to remind other people requires
        delivery to those people. For a future time, schedule the action with future_task.
        Only call this tool when the owner's own reminder is due. Never include credentials.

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
        if execution := event.get_extra("cron_execution"):
            execution.tool_completed = True
        return "Added to today's reminders."

    @filter.llm_tool(name="report_bot_item")
    async def report_bot_item(
        self,
        event: AstrMessageEvent,
        title: str,
        content: str,
        status: str,
        item_id: str | None = None,
        version: int = 0,
        follow_up: str = "",
        suggestions: list[str] | None = None,
        recommendation: str = "",
    ) -> str:
        """Report real delegated work to the owner's inbox, one item per decision or outcome.
        Use needs_you for a concrete question that blocks work. Suggest brief, relevant replies
        when real options exist. The owner can also type their own reply. Wait for the answer.
        Describe the business decision in plain language. Keep tool names and JSON out of the card.
        Use working only during this turn. Before stopping, update the same item with its ID
        and version to waiting for an external result, needs_you, done with evidence or canceled.
        A pending outcome for the answered task applies when the turn succeeds. Do not repeat it.
        Never use for simple reminders, greetings, credentials or tool authorization.
        An owner answer is not permission to send a message.

        Args:
            title(string): Brief action or outcome in the owner's language.
            content(string): Question or concise progress and evidence. No secrets.
            status(string): needs_you, working, waiting, done or canceled.
            item_id(string): Previous ID when updating. Omit to continue the task just answered. Use an empty string for a separate new task.
            version(number): Latest returned version when updating, 0 when creating.
            follow_up(string): Optional future ISO timestamp with offset for waiting items.
            suggestions(array[string]): Up to four distinct replies in the owner's language, each at most 80 characters. Only for needs_you. Do not include a custom reply option.
            recommendation(string): When one option is preferable, put it first and explain why here in one short sentence. Omit when there is no clear preference.
        """
        try:
            scope = _scope(event)
            if (
                (question := event.get_extra("inbox_question")) is not None
                and not item_id
                and status == "needs_you"
            ):
                choices, reason = checked_options(suggestions, recommendation)
                question.update(
                    content=checked_text(content, 2000),
                    suggestions=choices,
                    recommendation=reason,
                )
                return "The question will appear on the current item. Do not post it again."
            if event.get_extra("read_only_reply") is True:
                return "error: An incoming message can only request a decision for its current reply."
            if (
                not scope.session_id
                and event.get_platform_name() == "haulbot_workbench"
            ):
                return "error: a bot item needs a conversation."
            when = datetime.fromisoformat(follow_up) if follow_up else None
            if when and when.tzinfo is None:
                return "error: follow_up requires a timezone offset."
            fields = {
                "title": title,
                "content": content,
                "status": status,
                "follow_up": when.timestamp() if when else None,
                "suggestions": suggestions,
                "recommendation": recommendation,
            }
            if (inbox := event.get_extra("inbox_turn")) and inbox.answer:
                current = event.get_extra("working_items", {}).get(inbox.answer.id)
                if item_id is None:
                    if current is None:
                        raise ItemConflict
                    item_id, version = current.id, current.version
                if item_id == inbox.answer.id and status in TASK_RESULTS:
                    if current is None or version != current.version:
                        raise ItemConflict
                    if not inbox.can_report(status):
                        return "error: A task step failed or remains unconfirmed. Do not repeat unconfirmed operations or claim success."
                    inbox.pending_report = (version, checked_report(**fields))
                    return json.dumps(
                        {"item_id": item_id, "version": version, "pending": status}
                    )
            item = await self.context.attention.report(
                scope,
                item_id=item_id or "",
                version=version,
                task_context=inbox.task_context if inbox else None,
                **fields,
            )
            self.context.attention.track_work(event, item)
        except ItemConflict:
            return (
                "error: this item has changed or cannot be updated. Do not recreate it."
            )
        except (ActionDenied, ValueError) as exc:
            return f"error: {exc}"
        return json.dumps(
            {"item_id": item.id, "version": item.version, "status": item.status}
        )
