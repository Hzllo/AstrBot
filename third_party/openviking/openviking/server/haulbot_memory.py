# Copyright (c) 2026 HAULGO LOGISTICS
# SPDX-License-Identifier: AGPL-3.0
"""Managed, single-owner MCP operations over the official OpenViking services."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from openviking.core.namespace import canonical_session_root, canonical_user_root
from openviking.core.uri_validation import validate_request_viking_uri
from openviking.message.part import part_from_dict
from openviking.observability.events import try_publish_event
from openviking.server.identity import Role
from openviking.service.task_tracker import get_task_tracker
from openviking.session.memory.utils.content_visibility import visible_content
from openviking_cli.exceptions import (
    ConflictError,
    FailedPreconditionError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
)

_locks: dict[str, asyncio.Lock] = {}


def scoped_uri(value: object, ctx, *, read: bool = False) -> str:
    """Constrain managed operations to the owner's content, never internal state."""
    if any(char in str(value) for char in ("%", "?", "#", "\\", "\x00")):
        raise InvalidArgumentError("Invalid memory URI")
    uri = validate_request_viking_uri(str(value), ctx).rstrip("/")
    decoded = unquote(uri)
    if any(part in {".", ".."} or part.startswith(".") for part in decoded.split("/")):
        raise InvalidArgumentError("Hidden and relative memory paths are not allowed")
    roots = [
        f"{canonical_user_root(ctx)}/memories",
        f"{canonical_user_root(ctx)}/resources",
        "viking://resources",
    ]
    if read:
        roots.append(canonical_session_root(ctx))
    if not any(uri == root or uri.startswith(root + "/") for root in roots):
        raise PermissionDeniedError("Memory URI is outside the owner content scope")
    return uri


def session_id(value: object) -> str:
    value = str(value)
    if not re.fullmatch(r"hb-[a-f0-9]{32}", value):
        raise InvalidArgumentError("Only HaulBot source sessions are available")
    return value


def bounded_int(value: object, default: int = 50, maximum: int = 200) -> int:
    result = int(default if value is None else value)
    if not 1 <= result <= maximum:
        raise InvalidArgumentError("Invalid memory page limit")
    return result


def public_result(value):
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


async def memory_stats(service, ctx, arguments: dict, runtime) -> dict:
    """Read the native usage projection with owner-scoped query permissions."""
    if runtime is None:
        return {
            "enabled": False,
            "timezone": "local",
            "summary": None,
            "daily_usage": {"start_date": "", "end_date": "", "items": []},
            "activity": {"start_date": "", "end_date": "", "items": []},
        }
    await runtime.worker.flush()
    query = runtime.api_service
    owner = replace(ctx, role=Role.USER)
    timezone = arguments.get("timezone")
    today = date.fromisoformat(query.today(timezone))
    end = today.isoformat()
    daily_start = (today - timedelta(days=13)).isoformat()
    activity_start = (today - timedelta(days=364)).isoformat()
    summary, daily, activity = await asyncio.gather(
        query.dashboard_summary(owner, timezone_name=timezone),
        query.token_series(
            ctx=owner,
            start_date=daily_start,
            end_date=end,
            bucket="day",
            timezone_name=timezone,
        ),
        query.context_commits(
            ctx=owner,
            start_date=activity_start,
            end_date=end,
            bucket="hour",
            timezone_name=timezone,
        ),
    )
    # The upstream inventory counts shared resources; include imported owner resources too.
    try:
        resources = await service.fs.stat(f"{canonical_user_root(owner)}/resources", ctx=owner)
    except NotFoundError:
        resources = {}
    counts = summary["context_counts"]
    owner_files = max(0, int(resources.get("count") or 0))
    counts["files"] += owner_files
    counts["total"] += owner_files
    by_date = {}
    for row in activity["items"]:
        by_date[row["date"]] = by_date.get(row["date"], 0) + row["total"]
    return {
        "enabled": True,
        "timezone": str(query._resolve_tz(timezone)),
        "summary": summary,
        "daily_usage": {"start_date": daily_start, "end_date": end, "items": daily["items"]},
        "activity": {
            "start_date": activity_start,
            "end_date": end,
            "items": [{"date": day, "count": count} for day, count in by_date.items()],
        },
    }


async def retrieve_content(service, ctx, arguments: dict) -> dict:
    """Run native retrieval only within the owner's visible content roots."""
    mode = arguments.get("mode", "find")
    category = arguments.get("context_type", "all")
    query = arguments.get("query")
    limit = bounded_int(arguments.get("limit"), default=10, maximum=100)
    if mode not in {"find", "search", "grep", "glob"} or category not in {
        "all",
        "memory",
        "resource",
    }:
        raise InvalidArgumentError("Invalid retrieval mode or context type")
    if not isinstance(query, str) or not query.strip() or len(query) > 16000 or "\x00" in query:
        raise InvalidArgumentError("A query of at most 16000 characters is required")
    if mode == "glob" and (
        query.startswith("/")
        or "://" in query
        or any(part in {".", ".."} for part in query.split("/"))
    ):
        raise InvalidArgumentError("A relative glob pattern is required")
    roots = []
    if category in {"all", "memory"}:
        roots.append(f"{canonical_user_root(ctx)}/memories")
    if category in {"all", "resource"}:
        roots.extend([f"{canonical_user_root(ctx)}/resources", "viking://resources"])
    if arguments.get("uri"):
        uri = scoped_uri(arguments["uri"], ctx)
        if not any(uri == root or uri.startswith(root + "/") for root in roots):
            raise InvalidArgumentError("The URI does not match the selected context type")
        roots = [uri]
    if mode in {"find", "search"}:
        result = public_result(
            await getattr(service.search, mode)(
                query=query,
                ctx=ctx,
                target_uri=roots,
                limit=limit,
            )
        )
        matches = result.get("memories", []) + result.get("resources", [])
    elif mode == "grep":
        result = await service.fs.grep(
            uri=roots,
            pattern=query,
            ctx=ctx,
            node_limit=limit,
            case_insensitive=bool(arguments.get("case_insensitive", False)),
        )
        matches = result.get("matches", [])
    else:
        result = await service.fs.glob(query, ctx=ctx, uri=roots, node_limit=limit)
        matches = result.get("matches", [])
    items = []
    seen = set()
    for match in matches:
        match = {"uri": match} if isinstance(match, str) else match
        try:
            uri = scoped_uri(match.get("uri", ""), ctx)
        except (InvalidArgumentError, PermissionDeniedError):
            continue
        if not any(uri == root or uri.startswith(root + "/") for root in roots):
            continue
        key = (uri, match.get("line"))
        if key in seen:
            continue
        seen.add(key)
        item = {
            "uri": uri,
            "name": uri.rsplit("/", 1)[-1],
            "context_type": "memory" if "/memories/" in uri else "resource",
        }
        if mode in {"find", "search"}:
            item["abstract"] = await service.fs.make_visible(
                uri, str(match.get("abstract", "")), ctx
            )
            score = float(match.get("score") or 0)
            item["score"] = score if math.isfinite(score) else 0
        elif mode == "grep":
            item["line"] = int(match.get("line") or 0)
            item["match"] = await service.fs.make_visible(uri, str(match.get("content", "")), ctx)
        items.append(item)
    if mode in {"find", "search"}:
        items.sort(key=lambda item: item["score"], reverse=True)
        try_publish_event(
            "mcp.operation",
            {
                "operation": mode,
                "account_id": ctx.account_id,
                "user_id": ctx.user.user_id,
                "result_count": len(items[:limit]),
            },
        )
    return {"mode": mode, "items": items[:limit], "total": len(items[:limit])}


async def ingest_turn(service, ctx, arguments: dict) -> dict:
    """Append source events under native locks, then commit the native Session."""
    sid = session_id(arguments["session_id"])
    messages = arguments.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 1000:
        raise InvalidArgumentError("A turn must contain 1 to 1000 messages")
    specs = []
    for item in messages:
        source = item.get("source_id")
        if not isinstance(source, str) or not source or len(source) > 200:
            raise InvalidArgumentError("A stable source_id is required")
        role = item.get("role")
        if role not in {"user", "assistant"}:
            raise InvalidArgumentError("Unsupported source role")
        payload_hash = hashlib.sha256(
            json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        source_hash = hashlib.sha256(source.encode()).hexdigest()
        specs.append(
            {
                "message_id": f"hb_{source_hash}_{payload_hash}",
                "role": role,
                "parts": [part_from_dict(part) for part in item["parts"]],
                "created_at": item.get("created_at"),
                "turn_id": item.get("turn_id"),
                "source_message_ids": [source],
                "interrupted": item.get("interrupted", False),
            }
        )
    async with _locks.setdefault(f"{ctx.account_id}/{sid}", asyncio.Lock()):
        session = await service.sessions.open(sid, ctx, auto_create=True)
        delivered = await session.add_messages_async(specs, idempotent=True)
        if session.messages:
            return await service.sessions.commit_async(sid, ctx, keep_recent_count=0)
        return await session.get_haulbot_delivery_receipt([message.id for message in delivered])


async def dispatch(
    service, ctx, operation: str, arguments: dict[str, Any], *, usage_runtime=None
) -> Any:
    """Dispatch a fixed management surface without exposing arbitrary APIs."""
    if os.environ.get("HAULBOT_MANAGED_MEMORY") != "1" or ctx.user.user_id != "owner":
        raise PermissionDeniedError("This tool is only available to the managed HaulBot owner")
    a = arguments
    limit = bounded_int(a.get("limit"))
    if operation == "stats.get":
        return await memory_stats(service, ctx, a, usage_runtime)
    if operation == "retrieval.query":
        return await retrieve_content(service, ctx, a)
    if operation == "ingest_turn":
        return await ingest_turn(service, ctx, a)
    if operation == "files.list" or operation == "experiences.list":
        uri = a.get(
            "uri",
            "viking://~/memories/experiences"
            if operation.startswith("experiences")
            else "viking://~/memories",
        )
        page = await service.fs.ls(
            scoped_uri(uri, ctx),
            ctx=ctx,
            output="original",
            node_limit=limit,
            offset=max(0, int(a.get("offset", 0))),
            recursive=bool(a.get("recursive", False)),
        )
        return {"items": page.entries, "has_more": page.has_more}
    if operation in {"files.read", "experiences.detail"}:
        uri = scoped_uri(a["uri"], ctx, read=True)
        _, raw = await service.fs._read_content(uri, ctx, max_bytes=1024 * 1024)
        content = await service.fs.make_visible(uri, raw, ctx)
        live = await service.mcps.read_live_context(content, ctx)
        return {
            "uri": uri,
            "content": live if live is not None else content,
            "revision": hashlib.sha256(raw.encode()).hexdigest(),
            "editable": live is None
            and content == visible_content(raw, uri=uri)
            and "/sessions/" not in uri,
        }
    if operation == "files.write":
        uri = scoped_uri(a["uri"], ctx)
        content = a.get("content")
        if not isinstance(content, str) or len(content.encode()) > 1024 * 1024:
            raise InvalidArgumentError("Text content exceeds the 1 MiB limit")

        async def check_revision(uris, *, lease_ref, write):
            # The native coordinator holds the target lease through this check and write.
            try:
                _, raw = await service.fs._read_content(uri, ctx, max_bytes=1024 * 1024)
            except NotFoundError:
                raw = None
            expected = a.get("expected_revision")
            if raw is not None:
                projected = await service.fs.make_visible(uri, raw, ctx)
                if projected != visible_content(raw, uri=uri):
                    raise PermissionDeniedError("Privacy-projected content is read-only")
                if service.mcps._parse_live_context_node(raw) is not None:
                    raise PermissionDeniedError("Use the arranger to manage live context nodes")
            if raw is not None and hashlib.sha256(raw.encode()).hexdigest() != expected:
                raise ConflictError("The file changed; reopen it before saving")
            if raw is None and expected is not None:
                raise ConflictError("The file was deleted; reopen it before saving")
            return await write()

        return await service.fs.write(
            uri,
            content,
            ctx=ctx,
            mode="replace",
            wait=True,
            commit_content=check_revision,
        )
    if operation == "files.delete":
        uri = scoped_uri(a["uri"], ctx)
        if uri in {
            "viking://resources",
            f"{canonical_user_root(ctx)}/memories",
            f"{canonical_user_root(ctx)}/resources",
        }:
            raise InvalidArgumentError("Cannot delete a content root")
        return await service.fs.rm(
            uri, ctx=ctx, recursive=bool(a.get("recursive", False)), wait=True
        )
    if operation == "files.import":
        root = Path(os.environ["HAULBOT_MEMORY_IMPORT_DIR"]).resolve(strict=True)
        raw_path = Path(a["path"])
        path = raw_path.resolve(strict=True)
        if not path.is_file() or not path.is_relative_to(root) or raw_path.is_symlink():
            raise PermissionDeniedError("Import file is outside the managed staging directory")
        target = scoped_uri(a.get("target_uri", "viking://~/resources"), ctx)
        return await service.resources.add_resource(
            str(path),
            ctx=ctx,
            parent=target,
            wait=True,
            allow_local_path_resolution=True,
        )
    if operation == "files.search":
        query = str(a.get("query", ""))
        if not query.strip() or len(query) > 16000:
            raise InvalidArgumentError("A query of at most 16000 characters is required")
        roots = (
            [scoped_uri(a["uri"], ctx)]
            if a.get("uri")
            else [
                f"{canonical_user_root(ctx)}/memories",
                f"{canonical_user_root(ctx)}/resources",
                "viking://resources",
            ]
        )
        items = []
        for root in roots:
            result = public_result(
                await service.search.find(query=query, ctx=ctx, target_uri=root, limit=limit)
            )
            for key in ("memories", "resources"):
                items.extend(result.get(key, []))
        try_publish_event(
            "mcp.operation",
            {
                "operation": "find",
                "account_id": ctx.account_id,
                "user_id": ctx.user.user_id,
                "result_count": min(len(items), limit),
            },
        )
        return {"items": sorted(items, key=lambda item: item.get("score", 0), reverse=True)[:limit]}
    if operation.startswith("sources."):
        action = operation.split(".")[1]
        name = str(a.get("name", ""))
        if action == "list":
            return await service.mcps.list(ctx, target_uri=f"{canonical_user_root(ctx)}/tools")
        if action == "validate":
            return await service.mcps.validate(name, str(a["url"]), a.get("headers", {}))
        if action == "save":
            return await service.mcps.add(name, str(a["url"]), a.get("headers", {}), ctx, wait=True)
        if action == "delete":
            return await service.mcps.remove(name, ctx)
        if action == "sync":
            return await service.mcps.sync(name, ctx, wait=True)
        if action == "status":
            return await service.mcps.status(name, ctx)
        if action == "show":
            return await service.mcps.show(name, ctx)
    if operation == "mounts.list":
        if a.get("name"):
            return await service.mcps.mounts(str(a["name"]), a.get("tool"), ctx)
        registry = await service.mcps.list(ctx, target_uri=f"{canonical_user_root(ctx)}/tools")
        items = []
        for server in registry["servers"]:
            page = await service.mcps.mounts(
                server["name"], None, ctx, target_uri=server["root_uri"]
            )
            items.extend(page["mounts"])
        return {"items": items}
    if operation == "mounts.unmount":
        return await service.mcps.unmount(scoped_uri(a["node_uri"], ctx), ctx, wait=True)
    if operation == "mounts.mount":
        tool_uri = str(a["tool_uri"])
        document = await service.mcps._tool(tool_uri, ctx)
        annotations = document.get("tool", {}).get("annotations") or {}
        if (
            annotations.get("readOnlyHint") is not True
            or annotations.get("destructiveHint") is True
        ):
            raise PermissionDeniedError("Automatic context nodes require a declared read-only tool")
        return await service.mcps.mount(
            tool_uri,
            scoped_uri(a["node_uri"], ctx),
            str(a["title"]),
            a.get("description"),
            min(120, max(1, int(a.get("timeout_seconds", 30)))),
            a.get("arguments", {}),
            ctx,
            wait=True,
        )
    if operation in {"experiences.trajectories", "experiences.outcomes"}:
        uri = scoped_uri(a["uri"], ctx)
        kwargs = {"experience_uri": uri, "ctx": ctx}
        if operation.endswith("trajectories"):
            return await service.agent_evolution.list_trajectories_by_experience(
                **kwargs, limit=limit, offset=max(0, int(a.get("offset", 0)))
            )
        return await service.agent_evolution.get_experience_outcome_distribution(**kwargs)
    if operation == "sessions.list":
        return await service.sessions.sessions(ctx)
    if operation == "sessions.detail":
        session = await service.sessions.get(session_id(a["session_id"]), ctx, auto_create=False)
        return {
            **session.meta.to_dict(),
            "context": await session.get_session_context(),
        }
    if operation == "sessions.archive":
        session = await service.sessions.get(session_id(a["session_id"]), ctx, auto_create=False)
        return await session.get_session_archive(str(a["archive_id"]))
    if operation == "commit_session":
        return await service.sessions.commit_async(
            session_id(a["session_id"]), ctx, keep_recent_count=0
        )
    if operation == "tasks.list":
        tasks = await get_task_tracker().list_tasks(
            account_id=ctx.account_id,
            user_id=ctx.user.user_id,
            limit=limit,
            status=a.get("status"),
        )
        return [task.to_dict() for task in tasks]
    if operation == "tasks.receipts":
        task_ids = a.get("task_ids")
        if (
            not isinstance(task_ids, list)
            or not 1 <= len(task_ids) <= 1000
            or not all(
                isinstance(task_id, str) and task_id.strip() and len(task_id) <= 128
                for task_id in task_ids
            )
        ):
            raise InvalidArgumentError("1 to 1000 bounded task IDs are required")
        try:
            session = await service.sessions.open(
                session_id(a.get("session_id")), ctx, auto_create=False
            )
        except NotFoundError as exc:
            raise FailedPreconditionError("Managed task source session is unavailable") from exc
        return await session.get_haulbot_task_receipts(task_ids)
    if operation in {"task_status", "tasks.detail"}:
        task = await get_task_tracker().get(
            str(a["task_id"]), account_id=ctx.account_id, user_id=ctx.user.user_id
        )
        if task is None:
            raise InvalidArgumentError("Memory task not found or expired")
        return task.to_dict()
    if operation == "tasks.retry":
        return await service.sessions.retry_archive(
            session_id(a["session_id"]),
            str(a["archive_id"]),
            ctx,
            expected_messages_sha256=str(a["messages_sha256"]),
        )
    raise InvalidArgumentError("Unknown managed memory operation")
