"""Optional local embeddings for schema retrieval."""

import math
import os
from collections.abc import Mapping, Sequence
from typing import Protocol
from urllib.parse import urlparse

import httpx

from app.core.config import SearchConfig


class EmbeddingProviderError(RuntimeError):
    """An embedding provider failed without exposing request contents."""


class EmbeddingProvider(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def aclose(self) -> None: ...


class OllamaEmbeddingProvider:
    """Generate vectors through Ollama's local embedding endpoint."""

    batch_size = 64

    def __init__(
        self,
        model: str = "embeddinggemma",
        endpoint: str = "http://127.0.0.1:11434",
        timeout_seconds: int = 20,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        parsed = urlparse(endpoint)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Ollama embeddings must use a loopback HTTP endpoint.")
        if not model.strip():
            raise ValueError("Embedding model must not be blank.")
        self.model = model
        self.endpoint = endpoint.rstrip("/")
        self.client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        normalized: list[list[float]] = []
        dimensions: int | None = None
        try:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                response = await self.client.post(
                    f"{self.endpoint}/api/embed",
                    json={"model": self.model, "input": list(batch), "truncate": False},
                )
                response.raise_for_status()
                vectors = response.json()["embeddings"]
                if not isinstance(vectors, list) or len(vectors) != len(batch):
                    raise ValueError("Embedding count did not match input count.")
                for vector in vectors:
                    if not isinstance(vector, list) or not vector:
                        raise ValueError("Embedding vector is empty.")
                    values = [float(value) for value in vector]
                    if not all(math.isfinite(value) for value in values):
                        raise ValueError("Embedding vector contains a non-finite value.")
                    if dimensions is not None and len(values) != dimensions:
                        raise ValueError("Embedding dimensions are inconsistent.")
                    dimensions = len(values)
                    normalized.append(values)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise EmbeddingProviderError("Local embedding provider is unavailable.") from exc
        return normalized

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()


def create_embedding_provider(
    config: SearchConfig,
    environ: Mapping[str, str] | None = None,
) -> EmbeddingProvider | None:
    """Create the explicitly selected embedding provider; lexical is the default."""

    environment = os.environ if environ is None else environ
    selected = environment.get(
        "SCHEMA_EMBEDDING_PROVIDER", config.embedding_provider
    ).strip().lower()
    if selected == "lexical":
        return None
    if selected != "ollama":
        raise ValueError("Unsupported schema embedding provider.")
    return OllamaEmbeddingProvider(
        model=environment.get("SCHEMA_EMBEDDING_MODEL", config.embedding_model),
        endpoint=environment.get("OLLAMA_HOST", config.embedding_endpoint),
        timeout_seconds=config.embedding_timeout_seconds,
    )
