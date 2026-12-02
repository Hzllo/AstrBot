"""An authenticated loopback embedding endpoint for the managed memory core."""

import secrets

from aiohttp import web

from .sources.local_embedding_source import (
    LOCAL_EMBEDDING_MODEL,
    LocalEmbeddingProvider,
)


class SharedEmbeddingServer:
    def __init__(self, provider: LocalEmbeddingProvider) -> None:
        self.provider = provider
        self.token = secrets.token_urlsafe(32)
        self.base_url = ""
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        if self._runner is not None:
            return
        app = web.Application(client_max_size=1024 * 1024)
        app.router.add_post("/v1/embeddings", self._embed)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, host="127.0.0.1", port=0)
            await site.start()
            port = runner.addresses[0][1]
        except BaseException:
            await runner.cleanup()
            raise
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self._runner = runner

    async def _embed(self, request: web.Request) -> web.Response:
        if not secrets.compare_digest(
            request.headers.get("Authorization", "").encode(),
            f"Bearer {self.token}".encode(),
        ):
            raise web.HTTPUnauthorized()
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid embedding request.")
            if payload.get("model") != LOCAL_EMBEDDING_MODEL:
                raise ValueError("Unknown embedding model.")
            if payload.get("encoding_format", "float") != "float":
                raise ValueError("Only float encoding is supported.")
            value = payload.get("input")
            texts = [value] if isinstance(value, str) else value
            if not isinstance(texts, list) or not texts:
                raise ValueError("Text input is required.")
            vectors, token_count = await self.provider.get_embeddings_with_usage(texts)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="Invalid embedding request.") from None
        except RuntimeError:
            raise web.HTTPServiceUnavailable(
                text="Local embedding is unavailable."
            ) from None
        return web.json_response(
            {
                "object": "list",
                "model": LOCAL_EMBEDDING_MODEL,
                "data": [
                    {"object": "embedding", "index": i, "embedding": vector}
                    for i, vector in enumerate(vectors)
                ],
                "usage": {"prompt_tokens": token_count, "total_tokens": token_count},
            }
        )

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self.base_url = ""
