"""Single-owner dashboard use cases for the managed OpenViking core."""

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from astrbot.core.provider.sources.local_embedding_source import (
    DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
    LOCAL_EMBEDDING_DIMENSION,
    LOCAL_EMBEDDING_MODEL,
    LocalEmbeddingProvider,
)
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.dashboard.responses import ApiError


class MemoryService:
    def __init__(self, core_lifecycle) -> None:
        self.core = core_lifecycle

    @property
    def manager(self):
        manager = getattr(self.core, "memory_manager", None)
        if manager is None:
            raise ApiError("Long-term memory is unavailable.", status_code=503)
        return manager

    @staticmethod
    def _uri(uri: str, *, read_source: bool = False) -> str:
        uri = uri.rstrip("/")
        if (
            len(uri) > 2048
            or any(c in uri for c in ("?", "#", "\\", "\x00", "%"))
            or any(p in {".", ".."} for p in unquote(uri).split("/"))
        ):
            raise ApiError("Invalid memory URI.")
        roots = (
            "viking://~/memories",
            "viking://~/resources",
            "viking://resources",
            "viking://user/owner/memories",
            "viking://user/owner/resources",
        )
        if read_source:
            roots += ("viking://~/sessions", "viking://user/owner/sessions")
        if not any(uri == root or uri.startswith(root + "/") for root in roots):
            raise ApiError("This memory path is not available.", status_code=403)
        if any(part.startswith(".") for part in uri.split("/")[3:]):
            raise ApiError("Hidden memory paths are unavailable.", status_code=403)
        return uri

    @staticmethod
    def _items(value: Any) -> list[dict]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            for key in (
                "items",
                "entries",
                "sources",
                "servers",
                "mounts",
                "experiences",
                "trajectories",
            ):
                if isinstance(value.get(key), list):
                    return MemoryService._items(value[key])
        return []

    async def status(self) -> dict:
        value = self.manager.status()
        model = value.get("model") or {}
        provider = await self.core.provider_manager.get_provider_by_id(
            DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID
        )
        embedding = (
            provider.status()
            if isinstance(provider, LocalEmbeddingProvider)
            else {
                "provider_id": DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
                "model": LOCAL_EMBEDDING_MODEL,
                "dimension": LOCAL_EMBEDDING_DIMENSION,
                "ready": False,
            }
        )
        return {
            "enabled": value["enabled"],
            "profile_id": value["profile_id"],
            "state": value["state"],
            "model": {
                "provider_id": model.get("provider_id"),
                "model": model.get("model"),
                "ready": value["state"] == "ready",
            },
            "embedding": embedding,
            "pending_count": value.get("pending", 0),
            "failed_count": value.get("failed", 0),
            "error": value.get("last_error"),
        }

    async def settings(self, enabled: bool, profile_id: str) -> dict:
        await self.manager.configure(enabled=enabled, profile_id=profile_id)
        return await self.status()

    async def stats(self) -> dict:
        return await self.manager.call("stats.get", {})

    async def retrieve(self, payload: dict) -> dict:
        if not payload["query"].strip():
            raise ApiError("A retrieval query is required.")
        if payload.get("uri"):
            payload["uri"] = self._uri(payload["uri"])
        result = await self.manager.call("retrieval.query", payload)
        items = []
        for entry in self._items(result):
            try:
                uri = self._uri(entry.get("uri", ""))
            except ApiError:
                continue
            items.append(
                {
                    **{
                        key: entry[key]
                        for key in (
                            "context_type",
                            "abstract",
                            "score",
                            "line",
                            "match",
                        )
                        if key in entry
                    },
                    "uri": uri,
                    "name": entry.get("name") or uri.rsplit("/", 1)[-1],
                }
            )
        return {"mode": payload["mode"], "items": items, "total": len(items)}

    async def files(self, uri: str, *, offset: int = 0, limit: int = 50) -> dict:
        if uri.rstrip("/") in {"viking://~", "viking:", "viking://"}:
            return {
                "uri": "viking://~",
                "items": [
                    {"uri": "viking://~/memories", "name": "memories", "is_dir": True},
                    {
                        "uri": "viking://~/resources",
                        "name": "~/resources",
                        "is_dir": True,
                    },
                    {"uri": "viking://resources", "name": "resources", "is_dir": True},
                ],
                "has_more": False,
            }
        uri = self._uri(uri)
        value = await self.manager.call(
            "files.list", {"uri": uri, "offset": offset, "limit": limit}
        )
        items = []
        for entry in self._items(value):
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

    async def file(self, uri: str) -> dict:
        uri = self._uri(uri, read_source=True)
        value = await self.manager.call("files.read", {"uri": uri})
        if isinstance(value, dict):
            content = value.get("content", value.get("text", ""))
        else:
            content = value
        return {
            "uri": uri,
            "content": str(content or ""),
            "revision": value.get("revision") if isinstance(value, dict) else None,
            "editable": value.get("editable", False)
            if isinstance(value, dict)
            else False,
        }

    async def write(
        self, uri: str, content: str, expected_revision: str | None = None
    ) -> Any:
        return await self.manager.call(
            "files.write",
            {
                "uri": self._uri(uri),
                "content": content,
                "expected_revision": expected_revision,
            },
        )

    async def delete(self, uri: str) -> Any:
        uri = self._uri(uri)
        if uri in {
            "viking://~/memories",
            "viking://~/resources",
            "viking://resources",
            "viking://user/owner/memories",
            "viking://user/owner/resources",
        }:
            raise ApiError("Memory roots cannot be deleted.")
        return await self.manager.call("files.delete", {"uri": uri, "recursive": True})

    async def import_file(self, upload) -> Any:
        if upload is None:
            raise ApiError("A file is required.")
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in {".txt", ".md", ".pdf", ".docx", ".csv", ".json"}:
            raise ApiError("Unsupported memory file type.")
        staging = Path(get_astrbot_data_path()) / "memory" / "imports"
        await asyncio.to_thread(staging.mkdir, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=staging) as directory:
            path = Path(directory) / ("document" + suffix)
            await upload.save(path, max_bytes=32 * 1024 * 1024)
            return await self.manager.call("files.import", {"path": str(path)})

    async def search(self, query: str) -> Any:
        if not query.strip():
            raise ApiError("A search query is required.")
        result = await self.manager.call("files.search", {"query": query})
        items = []
        for entry in self._items(result):
            uri = entry.get("uri", "")
            try:
                self._uri(uri)
            except ApiError:
                continue
            items.append(
                {
                    "uri": uri,
                    "name": entry.get("name") or uri.rsplit("/", 1)[-1],
                    "is_dir": False,
                }
            )
        return {"items": items}

    @staticmethod
    def _source(payload: dict) -> dict:
        parsed = urlsplit(payload["url"])
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ApiError(
                "A Streamable HTTP URL without embedded credentials is required."
            )
        if parsed.query or parsed.fragment:
            raise ApiError("Put credentials in headers, not in the source URL.")
        headers = payload.get("headers", {})
        if any(
            "\r" in k + v or "\n" in k + v or len(k + v) > 8192
            for k, v in headers.items()
        ):
            raise ApiError("Invalid source headers.")
        return payload

    async def sources(self) -> dict:
        items = self._items(await self.manager.call("sources.list", {}))
        output = []
        for item in items:
            name = item.get("name")
            if not name:
                continue
            detail = await self.manager.call("sources.show", {"name": name})
            detail = detail if isinstance(detail, dict) else item
            tools = []
            for tool in self._items(detail.get("tools", [])):
                definition = tool.get("tool", tool)
                tools.append(
                    {
                        "uri": tool.get("uri", ""),
                        "name": definition.get("name", ""),
                        "description": definition.get("description"),
                        "input_schema": definition.get("inputSchema", {}),
                    }
                )
            output.append(
                {
                    "name": name,
                    "url": item.get("url", detail.get("url", "")),
                    "status": item.get("status"),
                    "tools": tools,
                }
            )
        return {"items": output}

    async def validate_source(self, payload: dict) -> Any:
        result = await self.manager.call("sources.validate", self._source(payload))
        return (
            {
                key: value
                for key, value in result.items()
                if key in {"valid", "status", "tools", "message"}
            }
            if isinstance(result, dict)
            else {"valid": bool(result)}
        )

    async def save_source(self, payload: dict) -> Any:
        await self.manager.call("sources.save", self._source(payload))
        return {"name": payload["name"]}

    async def mounts(self) -> dict:
        return {"items": self._items(await self.manager.call("mounts.list", {}))}

    async def mount(self, payload: dict) -> Any:
        self._uri(payload["node_uri"])
        if len(json.dumps(payload["arguments"])) > 65536:
            raise ApiError("Context arguments are too large.")
        return await self.manager.call("mounts.mount", payload)

    async def experiences(self, *, offset: int = 0, limit: int = 50) -> dict:
        value = await self.manager.call(
            "experiences.list", {"offset": offset, "limit": limit}
        )
        items = []
        for entry in self._items(value):
            if entry.get("isDir", entry.get("is_dir", False)):
                continue
            uri = entry.get("uri", "")
            self._uri(uri)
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
        trajectories = await self.manager.call(
            "experiences.trajectories", {"uri": self._uri(uri)}
        )
        outcomes = await self.manager.call(
            "experiences.outcomes", {"uri": self._uri(uri)}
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
