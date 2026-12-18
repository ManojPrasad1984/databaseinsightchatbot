import asyncio
import json

import httpx
import pytest

from app.core.config import SearchConfig
from app.providers.embeddings import (
    EmbeddingProviderError,
    OpenAIEmbeddingProvider,
    OllamaEmbeddingProvider,
    create_embedding_provider,
)


def test_ollama_embedding_provider_posts_batch_to_local_api():
    async def run():
        requests = []

        async def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"embeddings": [[1.0, 0.0], [0.0, 1.0]]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OllamaEmbeddingProvider(
            "embeddinggemma", "http://127.0.0.1:11434", client=client
        )
        vectors = await provider.embed(["the prompt", "a relation"])
        await client.aclose()

        assert vectors == [[1.0, 0.0], [0.0, 1.0]]
        assert str(requests[0].url) == "http://127.0.0.1:11434/api/embed"
        assert requests[0].read() == (
            b'{"model":"embeddinggemma","input":["the prompt","a relation"],"truncate":false}'
        )

    asyncio.run(run())


def test_ollama_embedding_provider_rejects_remote_plain_http_endpoint():
    with pytest.raises(ValueError, match="loopback"):
        OllamaEmbeddingProvider(endpoint="http://example.test:11434")


def test_ollama_embedding_provider_rejects_inconsistent_response():
    async def run():
        async def handler(_request):
            return httpx.Response(200, json={"embeddings": [[1.0]]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OllamaEmbeddingProvider(client=client)
        try:
            with pytest.raises(EmbeddingProviderError):
                await provider.embed(["one", "two"])
        finally:
            await client.aclose()

    asyncio.run(run())


def test_ollama_embedding_provider_splits_large_schema_batches():
    async def run():
        batch_lengths = []

        async def handler(request):
            batch_lengths.append(len(json.loads(request.read())["input"]))
            return httpx.Response(
                200,
                json={"embeddings": [[1.0, 0.0] for _ in range(batch_lengths[-1])]},
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OllamaEmbeddingProvider(client=client)
        try:
            vectors = await provider.embed([f"relation {index}" for index in range(65)])
        finally:
            await client.aclose()

        assert batch_lengths == [64, 1]
        assert len(vectors) == 65

    asyncio.run(run())


def test_embedding_provider_is_opt_in_and_local_only():
    assert create_embedding_provider(SearchConfig(provider="postgresql")) is None
    provider = create_embedding_provider(
        SearchConfig(provider="postgresql"),
        {"SCHEMA_EMBEDDING_PROVIDER": "ollama"},
    )
    assert isinstance(provider, OllamaEmbeddingProvider)
    assert provider.endpoint == "http://127.0.0.1:11434"
    asyncio.run(provider.aclose())


def test_openai_embeddings_use_configured_dimensions_and_sort_response():
    async def run():
        async def handler(request):
            assert request.url.path == "/v1/embeddings"
            assert request.headers["Authorization"] == "Bearer test-key"
            payload = json.loads(request.read())
            assert payload["dimensions"] == 2
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAIEmbeddingProvider(
            "text-embedding-3-small", SecretStr("test-key"), dimensions=2, client=client
        )
        try:
            assert await provider.embed(["first", "second"]) == [[1.0, 0.0], [0.0, 1.0]]
            assert provider.model == "text-embedding-3-small:2d"
        finally:
            await client.aclose()

    from pydantic import SecretStr

    asyncio.run(run())


def test_openai_embedding_provider_requires_api_key_when_selected():
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_embedding_provider(
            SearchConfig(provider="postgresql", embedding_provider="openai"), {}
        )
