"""Dashboard use cases for the account's remote OpenViking memory."""

import hashlib
from typing import Any
from urllib.parse import unquote

from astrbot.core.memory.manager import MemoryOperationError
from astrbot.dashboard.responses import ApiError

SHARED_RESOURCES = "viking://resources"


class MemoryService:
    def __init__(self, core_lifecycle) -> None:
        self.core = core_lifecycle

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
        return f"{root}/memories", f"{root}/resources", SHARED_RESOURCES

    def _uri(self, uri: str, *, read_source: bool = False) -> str:
        uri = uri.rstrip("/")
        if (
            len(uri) > 2048
            or any(c in uri for c in ("?", "#", "\\", "\x00", "%"))
            or any(p in {".", ".."} for p in unquote(uri).split("/"))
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
        memories, resources, shared = self._roots()
        roots = {
            "all": [memories, resources, shared],
            "memory": [memories],
            "resource": [resources, shared],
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
            memories, resources, shared = self._roots()
            return {
                "uri": "viking://",
                "items": [
                    {"uri": memories, "name": "memories", "is_dir": True},
                    {"uri": resources, "name": "~/resources", "is_dir": True},
                    {"uri": shared, "name": "resources", "is_dir": True},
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
            "editable": raw == content and "/sessions/" not in uri,
        }

    async def write(
        self, uri: str, content: str, expected_revision: str | None = None
    ) -> Any:
        uri = self._uri(uri)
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
        uri = self._uri(uri)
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
