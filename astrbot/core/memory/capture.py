"""Normalize acknowledged source events without recapturing recalled context."""

from __future__ import annotations

import hashlib
import json
import re

from astrbot.core.db.conversation import persistent_messages

_SECRET_FIELD = re.compile(
    r"(?i)(api[_-]?key|token|password|authorization|cookie|secret)"
)
_SECRET_TEXT = re.compile(
    r"(?i)(bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;\"']+"
)


def redact(value):
    """Remove credential fields and common secret assignments at the export boundary."""
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _SECRET_FIELD.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET_TEXT.sub(lambda match: match.group(1) + "[redacted]", value)
    return value


def source_session_id(cid: str) -> str:
    return "hb-" + hashlib.sha256(cid.encode()).hexdigest()[:32]


def event_messages(events, turn_id: str, status: str) -> list[dict]:
    """Convert committed native messages into official OpenViking message parts."""
    output = []
    pending_tools = {}
    observations = {}
    for event in events:
        data = event.payload or {}
        if (
            event.type == "plugin.haulbot_memory.tool"
            and data.get("turn_id") == turn_id
        ):
            observations.setdefault(data["call_id"], {}).update(data)
    for event in events:
        payload = event.payload or {}
        if event.type != "message.appended" or payload.get("turn_id") != turn_id:
            continue
        raw = payload.get("message")
        if not isinstance(raw, dict):
            continue
        for message in persistent_messages([raw]):
            role = message["role"]
            content = message.get("content")
            parts = []
            if isinstance(content, str) and content.strip():
                parts.append({"type": "text", "text": redact(content)})
            elif isinstance(content, list):
                parts.extend(
                    {"type": "text", "text": redact(part["text"])}
                    for part in content
                    if isinstance(part, dict)
                    and part.get("type") == "text"
                    and part.get("text")
                )
            for call in message.get("tool_calls", []):
                fn = call.get("function", {})
                try:
                    arguments = json.loads(fn.get("arguments", "{}"))
                except (TypeError, ValueError):
                    arguments = {"raw": fn.get("arguments", "")}
                pending_tools[call.get("id")] = (fn.get("name", ""), redact(arguments))
            if role == "tool":
                tool_id = message.get("tool_call_id", "")
                name, arguments = pending_tools.get(
                    tool_id, (message.get("name", ""), {})
                )
                observed = observations.get(tool_id, {})
                name = observed.get("name", name)
                arguments = observed.get("arguments", arguments)
                text = "\n".join(part["text"] for part in parts)
                tool_part = {
                    "type": "tool",
                    "tool_id": tool_id,
                    "tool_name": name,
                    "tool_input": arguments,
                    "tool_output": text,
                    "tool_status": observed.get("status", "unknown"),
                }
                if name == "haulbot_memory_read" and isinstance(
                    arguments.get("uri"), str
                ):
                    tool_part["tool_uri"] = arguments["uri"]
                parts = [tool_part]
                role = "assistant"
            if role not in {"user", "assistant"} or not parts:
                continue
            output.append(
                {
                    "source_id": event.event_id,
                    "role": role,
                    "parts": parts,
                    "created_at": event.created_at.isoformat(),
                    "turn_id": turn_id,
                    "interrupted": status != "completed",
                }
            )
    if not any(message["role"] == "user" for message in output):
        start = next(
            (
                event
                for event in events
                if event.type == "turn.started" and event.event_id == turn_id
            ),
            None,
        )
        permission = (
            (start.payload or {}).get("trigger", {}).get("haulbot_memory", {})
            if start
            else {}
        )
        if permission.get("allowed") is True and permission.get("input"):
            output.insert(
                0,
                {
                    "source_id": turn_id,
                    "role": "user",
                    "parts": [{"type": "text", "text": permission["input"]}],
                    "created_at": start.created_at.isoformat(),
                    "turn_id": turn_id,
                    "interrupted": status != "completed",
                },
            )
    return output
