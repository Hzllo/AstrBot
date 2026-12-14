"""The bundled BGE model shared by knowledge bases and virtual persons."""

import asyncio
import hashlib
import importlib.util
import math
import os
from pathlib import Path
from threading import Lock

from ..entities import ProviderType
from ..provider import EmbeddingProvider
from ..register import register_provider_adapter

DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID = "haulbot_local_embedding"
LOCAL_EMBEDDING_MODEL = "bge-small-zh-v1.5-f16"
LOCAL_EMBEDDING_DIMENSION = 512
LOCAL_EMBEDDING_SHA256 = (
    "ab9b81d9cd329c712eee379cf0068eabe6a5e2a01d0def61535eba9384085e2c"
)
LOCAL_EMBEDDING_CONFIG = {
    "id": DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
    "type": DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
    "provider_type": "embedding",
    "enable": True,
    "embedding_model": LOCAL_EMBEDDING_MODEL,
    "embedding_dimensions": LOCAL_EMBEDDING_DIMENSION,
    "model": LOCAL_EMBEDDING_MODEL,
    "builtin": True,
}


@register_provider_adapter(
    DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
    "HaulBot bundled local embedding",
    provider_type=ProviderType.EMBEDDING,
    provider_display_name="HaulBot local embedding",
)
class LocalEmbeddingProvider(EmbeddingProvider):
    """Own one native context; both consumers use symmetric normalized encoding."""

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        super().__init__(provider_config, provider_settings)
        self.set_model(LOCAL_EMBEDDING_MODEL)
        self.model = LOCAL_EMBEDDING_MODEL
        self._model = None
        self._lock = Lock()
        self._queue = asyncio.Semaphore(4)
        self._closed = False
        self._error: str | None = None

    @property
    def model_path(self) -> Path | None:
        value = os.environ.get("HAULBOT_EMBEDDING_MODEL_PATH")
        return Path(value).resolve() if value else None

    def status(self) -> dict:
        path = self.model_path
        available = bool(path and path.is_file())
        dependencies = importlib.util.find_spec("llama_cpp") is not None
        error = self._error
        if not available:
            error = "Bundled embedding model is unavailable."
        elif not dependencies:
            error = "Bundled embedding runtime is unavailable."
        return {
            "provider_id": DEFAULT_LOCAL_EMBEDDING_PROVIDER_ID,
            "model": LOCAL_EMBEDDING_MODEL,
            "dimension": LOCAL_EMBEDDING_DIMENSION,
            "ready": self._model is not None and not self._closed,
            "state": "ready" if self._model is not None else "pending_configuration",
            "error": error,
        }

    def _load(self):
        if self._model is not None:
            return self._model
        path = self.model_path
        if path is None or not path.is_file():
            raise RuntimeError("Bundled embedding model is unavailable.")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != LOCAL_EMBEDDING_SHA256:
            raise RuntimeError("Bundled embedding model checksum does not match.")
        from llama_cpp import Llama

        self._model = Llama(
            model_path=str(path),
            embedding=True,
            n_ctx=512,
            n_gpu_layers=0,
            verbose=False,
        )
        return self._model

    def _embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        # Native inference releases the GIL while mutating the same llama context.
        with self._lock:
            if self._closed:
                raise RuntimeError("Embedding provider is closed.")
            model = self._load()
            output = []
            token_count = 0
            for text in texts:
                vectors, count = model.embed(
                    text, normalize=True, truncate=True, return_count=True
                )
                if len(vectors) != LOCAL_EMBEDDING_DIMENSION or not all(
                    math.isfinite(x) for x in vectors
                ):
                    raise RuntimeError("Embedding runtime returned an invalid vector.")
                output.append(list(vectors))
                token_count += count
            return output, token_count

    async def get_embedding(self, text: str) -> list[float]:
        return (await self.get_embeddings([text]))[0]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        return (await self.get_embeddings_with_usage(text))[0]

    async def get_embeddings_with_usage(
        self, text: list[str]
    ) -> tuple[list[list[float]], int]:
        if len(text) > 128 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 131072
            for item in text
        ):
            raise ValueError("Embedding inputs must be nonempty bounded text batches.")
        if not text:
            return [], 0
        async with self._queue:
            try:
                result = await asyncio.to_thread(self._embed, text)
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                self._error = "Local embedding could not complete."
                raise RuntimeError(self._error) from exc
            self._error = None
            return result

    def get_dim(self) -> int:
        return LOCAL_EMBEDDING_DIMENSION

    def _close(self) -> None:
        with self._lock:
            self._closed = True
            if self._model is not None:
                self._model.close()
                self._model = None

    async def terminate(self) -> None:
        await asyncio.to_thread(self._close)
