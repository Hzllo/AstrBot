import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astrbot.core.provider.sources.local_embedding_source import (
    LOCAL_EMBEDDING_CONFIG,
    LocalEmbeddingProvider,
)


@pytest.mark.asyncio
async def test_one_native_context_serves_requests_and_is_closed(monkeypatch):
    provider = LocalEmbeddingProvider(LOCAL_EMBEDDING_CONFIG, {})
    native = SimpleNamespace(embed=Mock(return_value=([0.125] * 512, 4)), close=Mock())

    def load():
        provider._model = native
        return native

    monkeypatch.setattr(provider, "_load", load)
    first = await provider.get_embedding("检索问题")
    assert await provider.get_embeddings(["检索问题", "文档"]) == [first, first]
    native.embed.assert_any_call(
        "检索问题", normalize=True, truncate=True, return_count=True
    )
    await provider.terminate()
    native.close.assert_called_once()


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
