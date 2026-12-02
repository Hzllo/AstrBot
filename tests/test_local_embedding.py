import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import aiohttp
import pytest

from astrbot.core.provider.shared_embedding import SharedEmbeddingServer
from astrbot.core.provider.sources.local_embedding_source import (
    LOCAL_EMBEDDING_CONFIG,
    LOCAL_EMBEDDING_MODEL,
    LocalEmbeddingProvider,
)


@pytest.mark.asyncio
async def test_one_native_context_serves_both_consumers_and_is_closed(monkeypatch):
    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    native = SimpleNamespace(embed=Mock(return_value=([0.125] * 512, 4)), close=Mock())

    def load():
        provider._model = native
        return native

    monkeypatch.setattr(provider, "_load", load)
    server = SharedEmbeddingServer(provider)
    await server.start()
    try:
        direct = await provider.get_embedding("检索问题")
        async with aiohttp.ClientSession() as client:
            async with client.post(
                server.base_url + "/embeddings",
                headers={"Authorization": "Bearer " + server.token},
                json={"model": LOCAL_EMBEDDING_MODEL, "input": ["检索问题", "文档"]},
            ) as response:
                assert response.status == 200
                body = await response.json()
                assert body["data"][0]["embedding"] == direct
                assert [entry["index"] for entry in body["data"]] == [0, 1]
                assert body["usage"] == {"prompt_tokens": 8, "total_tokens": 8}
        native.embed.assert_any_call(
            "检索问题", normalize=True, truncate=True, return_count=True
        )
        assert native.embed.call_count == 3
    finally:
        await server.close()
        assert not provider._closed
        await provider.terminate()
    native.close.assert_called_once()


@pytest.mark.asyncio
async def test_embedding_endpoint_rejects_unauthorized_and_invalid_requests(
    monkeypatch,
):
    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    server = SharedEmbeddingServer(provider)
    await server.start()
    try:
        async with aiohttp.ClientSession() as client:
            url = server.base_url + "/embeddings"
            async with client.post(url, json={"input": "secret"}) as response:
                assert response.status == 401
            headers = {"Authorization": "Bearer " + server.token}
            for payload in (
                {"model": "other", "input": "text"},
                {"model": LOCAL_EMBEDDING_MODEL, "input": [1]},
                {"model": LOCAL_EMBEDDING_MODEL, "input": [""]},
                {
                    "model": LOCAL_EMBEDDING_MODEL,
                    "input": "text",
                    "encoding_format": "base64",
                },
            ):
                async with client.post(url, headers=headers, json=payload) as response:
                    assert response.status == 400
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_bad_native_vector_is_never_returned(monkeypatch):
    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    monkeypatch.setattr(
        provider,
        "_load",
        lambda: SimpleNamespace(embed=lambda *a, **k: ([float("nan")] * 512, 1)),
    )
    with pytest.raises(RuntimeError, match="could not complete"):
        await provider.get_embedding("input")


@pytest.mark.asyncio
async def test_native_inference_serializes_threads(monkeypatch):
    import threading
    import time

    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    active = threading.Lock()

    def embed(*args, **kwargs):
        assert active.acquire(blocking=False)
        try:
            time.sleep(0.01)
            return [0.125] * 512, 1
        finally:
            active.release()

    monkeypatch.setattr(provider, "_load", lambda: SimpleNamespace(embed=embed))
    results = await asyncio.gather(*(provider.get_embedding(str(i)) for i in range(6)))
    assert len(results) == 6


def test_model_checksum_is_enforced_before_native_load(monkeypatch, tmp_path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"not the bundled model")
    monkeypatch.setenv("HAULBOT_EMBEDDING_MODEL_PATH", str(model))
    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    with pytest.raises(RuntimeError, match="checksum"):
        provider._load()
