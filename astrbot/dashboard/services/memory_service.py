"""Dashboard use cases for the account's remote OpenViking memory."""

import hashlib
import re
import time
from typing import Any
from urllib.parse import unquote

import httpx

from astrbot.core import logger
from astrbot.core.memory.manager import MemoryOperationError
from astrbot.dashboard.responses import ApiError
from astrbot.dashboard.services.auth_service import (
    TMS_REQUEST_TIMEOUT_SECONDS,
    data_base_url,
)

# Published by the data service's team-memory compiler; nothing else writes here.
TEAM_ROOT = "viking://resources/team"
_TEAM_ENTRY_URI = re.compile(
    r"viking://resources/team/[A-Za-z0-9-]{1,64}/[A-Za-z0-9-]{1,64}/entry\.md"
)
TEAM_RELOGIN_MESSAGE = "需要重新登录 TMS 后查看团队资料"
TEAM_TMS_REQUIRED_MESSAGE = "团队资料需要使用 TMS 账号登录"
# A missing or expired TMS sign-in is not a Dashboard session failure, so it never
# uses 401, which the WebUI treats as signing the whole Dashboard out.
TEAM_TMS_STATUS = 409
TEAM_UNREACHABLE_MESSAGE = "暂时无法连接团队资料服务，请稍后重试"
# data HTTP status -> (HaulBot HTTP status, employee-facing message, client code)
TEAM_MEMORY_ERRORS = {
    400: (400, "团队资料请求参数不正确，请刷新后重试", None),
    403: (403, "当前账号没有查看团队资料的权限，请联系管理员", None),
    404: (404, "这条团队资料不存在或已被撤回", None),
    503: (503, "团队资料功能尚未开通，请联系管理员", None),
}
_TEAM_VERSION_CONFLICT = (
    412,
    "这条团队资料已更新，请刷新后重试",
    "TEAM_MEMORY_VERSION_CONFLICT",
)
TEAM_WITHDRAW_ERRORS = {
    **TEAM_MEMORY_ERRORS,
    403: (403, "当前账号没有删除团队资料的权限，请联系管理员", None),
    404: (404, "这条团队资料不存在或已被删除", "TEAM_MEMORY_NOT_FOUND"),
    412: _TEAM_VERSION_CONFLICT,
    428: _TEAM_VERSION_CONFLICT,
}


class MemoryService:
    def __init__(self, core_lifecycle, auth=None) -> None:
        self.core = core_lifecycle
        self.auth = auth

    @property
    def manager(self):
        manager = getattr(self.core, "memory_manager", None)
        if manager is None:
            raise ApiError("Long-term memory is unavailable.", status_code=503)
        return manager

    def _roots(self) -> tuple[str, ...]:
        try:
            root = self.manager.user_root
        except ValueError as exc:
            raise ApiError("Long-term memory is unavailable.", status_code=503) from exc
        # The account-wide resources outside the team directory are not shown.
        return f"{root}/memories", f"{root}/resources", TEAM_ROOT

    def _uri(self, uri: str, *, read_source: bool = False) -> str:
        uri = uri.rstrip("/")
        if (
            len(uri) > 2048
            or any(c in uri for c in ("?", "#", "\\", "\x00", "%"))
            or any(p in {".", ".."} for p in unquote(uri).split("/"))
            # An empty segment would slip past prefix checks such as the team root.
            or "" in uri.split("/")[3:]
        ):
            raise ApiError("Invalid memory URI.")
        roots = self._roots()
        if read_source:
            roots += (self.manager.user_root + "/sessions",)
        if not any(uri == root or uri.startswith(root + "/") for root in roots):
            raise ApiError("This memory path is not available.", status_code=403)
        if any(part.startswith(".") for part in uri.split("/")[3:]):
            raise ApiError("Hidden memory paths are unavailable.", status_code=403)
        return uri

    def require_session(self, tms_user_id: str | None) -> None:
        """Refuse personal memory calls of a session whose TMS account is not the
        current memory identity; local emergency sessions keep their behavior.

        Raises:
            ApiError: 503, the same as an unavailable memory service.
        """
        if not tms_user_id:
            return
        if getattr(self.manager, "tms_user_id", None) != tms_user_id:
            raise ApiError("Long-term memory is unavailable.", status_code=503)

    @staticmethod
    def _is_team(uri: str) -> bool:
        return uri == TEAM_ROOT or uri.startswith(TEAM_ROOT + "/")

    def _writable(self, uri: str) -> str:
        uri = self._uri(uri)
        # Team entries are published and withdrawn only through the data service.
        if self._is_team(uri):
            raise ApiError("团队资料由系统自动汇总，不能在这里修改或删除。", 403)
        return uri

    @staticmethod
    def _items(value: Any) -> list[dict]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            for key in (
                "items",
                "entries",
                "experiences",
                "trajectories",
            ):
                if isinstance(value.get(key), list):
                    return MemoryService._items(value[key])
        return []

    async def status(self) -> dict:
        value = self.manager.status()
        return {
            "state": value["state"],
            "account": value.get("account"),
            "user_root": value.get("user_root"),
            "pending_count": value.get("pending", 0),
            "failed_count": value.get("failed", 0),
            "error": value.get("last_error"),
        }

    def _matches(self, result: Any) -> list[dict]:
        items = []
        if not isinstance(result, dict):
            return items
        for key in ("memories", "resources"):
            for entry in self._items(result.get(key)):
                try:
                    uri = self._uri(str(entry.get("uri", "")))
                except ApiError:
                    continue
                items.append({**entry, "uri": uri})
        return sorted(items, key=lambda item: item.get("score") or 0, reverse=True)

    async def retrieve(self, payload: dict) -> dict:
        if not payload["query"].strip():
            raise ApiError("A retrieval query is required.")
        memories, resources, team = self._roots()
        roots = {
            "all": [memories, resources, team],
            "memory": [memories],
            "resource": [resources, team],
        }[payload["context_type"]]
        if payload.get("uri"):
            uri = self._uri(payload["uri"])
            if not any(uri == root or uri.startswith(root + "/") for root in roots):
                raise ApiError("The URI does not match the selected context type.")
            roots = [uri]
        result = await self.manager.api(
            "POST",
            f"/api/v1/search/{payload['mode']}",
            json={
                "query": payload["query"],
                "target_uri": roots,
                "limit": payload["limit"],
            },
        )
        items = [
            {
                **{key: entry[key] for key in ("abstract", "score") if key in entry},
                "uri": entry["uri"],
                "name": entry["uri"].rsplit("/", 1)[-1],
                "context_type": "memory"
                if entry["uri"].startswith(memories)
                else "resource",
            }
            for entry in self._matches(result)[: payload["limit"]]
        ]
        return {"mode": payload["mode"], "items": items, "total": len(items)}

    async def files(self, uri: str, *, offset: int = 0, limit: int = 50) -> dict:
        if uri.rstrip("/") in {"viking://~", "viking:", "viking://"}:
            memories, resources, team = self._roots()
            return {
                "uri": "viking://",
                "items": [
                    {"uri": memories, "name": "memories", "is_dir": True},
                    {"uri": resources, "name": "~/resources", "is_dir": True},
                    {"uri": team, "name": "team", "is_dir": True},
                ],
                "has_more": False,
            }
        uri = self._uri(uri)
        value = await self.manager.api(
            "GET",
            "/api/v1/fs/ls",
            params={
                "uri": uri,
                "output": "original",
                "offset": offset,
                "node_limit": limit,
            },
            envelope=True,
        )
        items = []
        for entry in self._items(value.get("result")):
            entry_uri = entry.get("uri") or uri + "/" + str(entry.get("name", ""))
            try:
                self._uri(entry_uri)
            except ApiError:
                continue
            items.append(
                {
                    "uri": entry_uri,
                    "name": entry.get("name") or entry_uri.rsplit("/", 1)[-1],
                    "is_dir": bool(
                        entry.get(
                            "isDir",
                            entry.get("is_dir", entry.get("type") == "directory"),
                        )
                    ),
                    "size": entry.get("size"),
                }
            )
        return {
            "uri": uri,
            "items": items,
            "has_more": bool(value.get("has_more", False)),
        }

    async def _raw(self, uri: str) -> str | None:
        try:
            raw = await self.manager.api(
                "GET", "/api/v1/content/read", params={"uri": uri, "raw": True}
            )
        except MemoryOperationError as exc:
            if exc.code == "NOT_FOUND":
                return None
            raise
        return str(raw or "")

    async def file(self, uri: str) -> dict:
        uri = self._uri(uri, read_source=True)
        content = str(
            await self.manager.api("GET", "/api/v1/content/read", params={"uri": uri})
            or ""
        )
        raw = await self._raw(uri)
        return {
            "uri": uri,
            "content": content,
            "revision": hashlib.sha256((raw or "").encode()).hexdigest(),
            # Privacy-projected or live-context files would lose data if saved back.
            "editable": raw == content
            and "/sessions/" not in uri
            and not self._is_team(uri),
        }

    async def write(
        self, uri: str, content: str, expected_revision: str | None = None
    ) -> Any:
        uri = self._writable(uri)
        # shortcut: check-then-write is not atomic; the official API has no revision guard.
        raw = await self._raw(uri)
        if raw is None and expected_revision is not None:
            raise ApiError("The file was deleted; reopen it before saving.", 409)
        if raw is not None and hashlib.sha256(raw.encode()).hexdigest() != (
            expected_revision
        ):
            raise ApiError("The file changed; reopen it before saving.", 409)
        return await self.manager.api(
            "POST",
            "/api/v1/content/write",
            json={"uri": uri, "content": content, "mode": "replace", "wait": True},
        )

    async def delete(self, uri: str) -> Any:
        uri = self._writable(uri)
        if uri in self._roots():
            raise ApiError("Memory roots cannot be deleted.")
        return await self.manager.api(
            "DELETE",
            "/api/v1/fs",
            params={"uri": uri, "recursive": True, "wait": True},
        )

    async def search(self, query: str) -> Any:
        if not query.strip():
            raise ApiError("A search query is required.")
        result = await self.manager.api(
            "POST",
            "/api/v1/search/find",
            json={"query": query, "target_uri": list(self._roots()), "limit": 50},
        )
        return {
            "items": [
                {
                    "uri": entry["uri"],
                    "name": entry["uri"].rsplit("/", 1)[-1],
                    "is_dir": False,
                }
                for entry in self._matches(result)
            ]
        }

    async def experiences(self, *, offset: int = 0, limit: int = 50) -> dict:
        root = self._roots()[0] + "/experiences"
        try:
            value = await self.manager.api(
                "GET",
                "/api/v1/fs/ls",
                params={
                    "uri": root,
                    "output": "original",
                    "offset": offset,
                    "node_limit": limit,
                },
                envelope=True,
            )
        except MemoryOperationError as exc:
            if exc.code == "NOT_FOUND":
                return {"items": [], "has_more": False}
            raise
        items = []
        for entry in self._items(value.get("result")):
            if entry.get("isDir", entry.get("is_dir", False)):
                continue
            uri = self._uri(entry.get("uri", ""))
            items.append(
                {
                    "uri": uri,
                    "name": entry.get("name") or uri.rsplit("/", 1)[-1],
                    "description": entry.get("abstract", entry.get("description")),
                    "updated_at": entry.get("mtime", entry.get("updated_at")),
                }
            )
        return {"items": items, "has_more": bool(value.get("has_more", False))}

    async def experience(self, uri: str) -> dict:
        result = await self.file(uri)
        params = {"experience_uri": self._uri(uri)}
        trajectories = await self.manager.api(
            "GET",
            "/api/v1/agent-evolution/experiences/trajectories",
            params=params,
        )
        outcomes = await self.manager.api(
            "GET", "/api/v1/agent-evolution/experiences/outcomes", params=params
        )
        result["trajectories"] = self._items(trajectories)
        result["outcomes"] = (
            {
                row["outcome"]: row["count"]
                for row in outcomes.get("outcome_distribution", [])
            }
            if isinstance(outcomes, dict)
            else None
        )
        return result

    def _team_token(self, tms_user_id: object) -> str:
        token = self.auth.tms_bearer(tms_user_id) if self.auth is not None else None
        if token is not None:
            return token
        if not tms_user_id:
            raise ApiError(
                TEAM_TMS_REQUIRED_MESSAGE,
                TEAM_TMS_STATUS,
                {"code": "TEAM_MEMORY_TMS_REQUIRED"},
            )
        raise ApiError(
            TEAM_RELOGIN_MESSAGE, TEAM_TMS_STATUS, {"code": "TEAM_MEMORY_TMS_RELOGIN"}
        )

    async def _team_call(
        self,
        method: str,
        path: str,
        tms_user_id: object,
        errors: dict[int, tuple[int, str, str | None]],
        *,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> tuple[int, dict]:
        """Call data's team-memory API with the session account's TMS Bearer.

        Data applies that account's current permissions; nothing is cached across
        accounts and the token never appears in responses or logs.

        Args:
            method: HTTP method.
            path: Path below ``/haulbot/team-memory``.
            tms_user_id: ``tms_user_id`` claim of the Dashboard session.
            errors: data status -> (HaulBot status, message, optional client code).
            params: Query parameters.
            headers: Extra request headers.

        Returns:
            The success status and JSON body.

        Raises:
            ApiError: Re-login is required or data rejected or failed the call.
        """
        token = self._team_token(tms_user_id)
        started_at = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=TMS_REQUEST_TIMEOUT_SECONDS, follow_redirects=False
            ) as client:
                response = await client.request(
                    method,
                    f"{data_base_url()}/haulbot/team-memory{path}",
                    params=params,
                    headers={**(headers or {}), "Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError as exc:
            logger.warning(
                "Team memory request failed method=%s error=%s elapsed_ms=%d",
                method,
                type(exc).__name__,
                int((time.monotonic() - started_at) * 1000),
            )
            raise ApiError(TEAM_UNREACHABLE_MESSAGE, status_code=502) from exc
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code in (200, 202) and isinstance(body, dict):
            return response.status_code, body
        detail = body.get("detail") if isinstance(body, dict) else None
        logger.warning(
            "Team memory request rejected method=%s http_status=%s detail=%s "
            "elapsed_ms=%d",
            method,
            response.status_code,
            detail if isinstance(detail, str) and len(detail) <= 64 else None,
            int((time.monotonic() - started_at) * 1000),
        )
        if response.status_code == 401:
            self.auth.forget_tms_bearer(token)
            raise ApiError(
                TEAM_RELOGIN_MESSAGE,
                TEAM_TMS_STATUS,
                {"code": "TEAM_MEMORY_TMS_RELOGIN"},
            )
        status_code, message, code = errors.get(
            response.status_code, (502, TEAM_UNREACHABLE_MESSAGE, None)
        )
        raise ApiError(message, status_code, {"code": code} if code else None)

    async def _can_withdraw_team(self, tms_user_id: object) -> bool:
        """Display-only: data still checks ``ai-config:manage`` on every withdrawal."""
        manager = getattr(self.core, "memory_manager", None)
        identity = await manager.identity.saved() if manager is not None else None
        return bool(
            identity
            and tms_user_id
            and identity.get("userId") == tms_user_id
            and identity.get("canWithdrawTeam") is True
        )

    async def team_entries(
        self,
        tms_user_id: object,
        *,
        category: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict:
        """List published team entries through the data service.

        Args:
            tms_user_id: ``tms_user_id`` claim of the Dashboard session.
            category: Optional data category filter.
            offset: Page offset.
            limit: Page size, 1-100.

        Returns:
            ``items`` with display fields, ``has_more`` and ``can_withdraw``.
        """
        params: dict[str, Any] = {"offset": offset, "limit": limit}
        if category:
            params["category"] = category
        _, body = await self._team_call(
            "GET", "/entries", tms_user_id, TEAM_MEMORY_ERRORS, params=params
        )
        items = []
        for entry in self._items(body.get("items")):
            uri, count = entry.get("uri"), entry.get("sourcePersonCount")
            revision = entry.get("revision")
            if (
                not isinstance(uri, str)
                or not _TEAM_ENTRY_URI.fullmatch(uri)
                or not isinstance(entry.get("entryId"), str)
                or isinstance(count, bool)
                or not isinstance(count, int)
            ):
                continue
            items.append(
                {
                    "entry_id": entry["entryId"],
                    "uri": uri,
                    "title": str(entry.get("title") or uri.rsplit("/", 2)[-2]),
                    "category": str(entry.get("category") or ""),
                    "source_person_count": count,
                    "updated_at": entry.get("updatedAt")
                    if isinstance(entry.get("updatedAt"), str)
                    else None,
                    "revision": revision
                    if isinstance(revision, int) and not isinstance(revision, bool)
                    else None,
                    "state": str(entry.get("state") or ""),
                }
            )
        return {
            "items": items,
            "has_more": body.get("hasMore") is True,
            "can_withdraw": await self._can_withdraw_team(tms_user_id),
        }

    async def withdraw_team_entry(
        self, tms_user_id: object, entry_id: str, revision: int
    ) -> dict:
        """Permanently withdraw one entry through data, guarded by its revision.

        Args:
            tms_user_id: ``tms_user_id`` claim of the Dashboard session.
            entry_id: data entry UUID.
            revision: Revision the administrator saw, sent as ``If-Match``.

        Returns:
            The withdrawal state, time and revision; ``created`` is false when the
            entry had already been withdrawn.
        """
        status, body = await self._team_call(
            "DELETE",
            f"/entries/{entry_id}",
            tms_user_id,
            TEAM_WITHDRAW_ERRORS,
            headers={"If-Match": f'"{revision}"'},
        )
        return {
            "entry_id": str(body.get("entryId") or entry_id),
            "state": str(body.get("state") or ""),
            "withdrawn_at": body.get("withdrawnAt")
            if isinstance(body.get("withdrawnAt"), str)
            else None,
            "revision": body.get("revision")
            if isinstance(body.get("revision"), int)
            else None,
            "created": status == 202,
        }
