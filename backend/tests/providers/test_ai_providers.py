import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import AIConfig
from app.core.settings import get_settings
from app.providers.ai import (
    AIProviderError,
    OllamaProvider,
    OpenAIChatProvider,
    create_ai_provider,
)


def test_local_profile_uses_local_ollama_without_paid_service():
    provider = create_ai_provider(get_settings("local").ai, {})

    assert isinstance(provider, OllamaProvider)
    assert provider.model == "qwen2.5:3b"
    assert provider.endpoint == "http://127.0.0.1:11434"
    asyncio.run(provider.aclose())


def test_mock_provider_never_generates_a_database_query():
    from app.providers.ai import MockAIProvider

    with pytest.raises(AIProviderError, match="test-only"):
        asyncio.run(MockAIProvider().complete([{"role": "user", "content": "hello"}]))


def test_ollama_provider_uses_local_chat_api():
    observed = {}

    async def handler(request: httpx.Request):
        observed["url"] = str(request.url)
        observed["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "message": {"content": "SELECT 1"},
            "prompt_eval_count": 4,
            "eval_count": 3,
        })

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OllamaProvider(model="qwen2.5:3b", client=client)
        try:
            result = await provider.complete([{"role": "user", "content": "count rows"}])
            assert result == "SELECT 1"
            assert provider.last_token_count == 7
        finally:
            await client.aclose()

    asyncio.run(run())

    assert observed["url"] == "http://127.0.0.1:11434/api/chat"
    assert observed["body"]["model"] == "qwen2.5:3b"
    assert observed["body"]["stream"] is False


@pytest.mark.parametrize(
    ("azure", "endpoint", "expected_path", "expected_header"),
    [
        (False, "https://api.openai.com/v1", "/v1/chat/completions", "Authorization"),
        (
            True,
            "https://example.openai.azure.com",
            "/openai/v1/chat/completions",
            "api-key",
        ),
    ],
)
def test_cloud_chat_providers_format_requests_without_network(
    azure, endpoint, expected_path, expected_header
):
    observed = {}

    async def handler(request: httpx.Request):
        observed["url"] = str(request.url)
        observed["headers"] = request.headers
        observed["body"] = __import__("json").loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "SELECT 1"}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3},
            },
        )

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAIChatProvider(
            model="deployment",
            endpoint=endpoint,
            api_key=SecretStr("test-key-never-print"),
            azure=azure,
            client=client,
        )
        observed["provider_repr"] = repr(provider)
        try:
            assert await provider.complete([{"role": "user", "content": "count rows"}]) == "SELECT 1"
            assert provider.last_token_count == 14
        finally:
            await client.aclose()

    asyncio.run(run())

    assert expected_path in observed["url"]
    assert observed["headers"][expected_header]
    assert "test-key-never-print" not in observed["provider_repr"]
    if azure:
        assert observed["body"]["max_tokens"] == 2000
    else:
        assert observed["body"]["max_completion_tokens"] == 2000
        assert "max_tokens" not in observed["body"]


def test_reasoning_models_use_supported_chat_completion_parameters():
    observed = {}

    async def handler(request: httpx.Request):
        observed["body"] = __import__("json").loads(request.content)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "OK"}}]},
        )

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAIChatProvider(
            model="gpt-6-luna",
            endpoint="https://api.openai.com/v1",
            api_key=SecretStr("test-key-never-print"),
            temperature=0,
            max_tokens=10,
            client=client,
        )
        try:
            assert await provider.complete([{"role": "user", "content": "say OK"}]) == "OK"
        finally:
            await client.aclose()

    asyncio.run(run())
    assert observed["body"]["max_completion_tokens"] == 10
    assert "temperature" not in observed["body"]


def test_factory_resolves_api_key_from_environment_without_exposing_it():
    config = AIConfig(
        provider="openai",
        model="small-model",
        api_key_env="TEST_OPENAI_KEY",
    )

    provider = create_ai_provider(config, {"TEST_OPENAI_KEY": "secret-value"})

    assert isinstance(provider, OpenAIChatProvider)
    assert "secret-value" not in repr(provider)
    asyncio.run(provider.aclose())


def test_azure_factory_requires_endpoint_and_key_before_use():
    config = AIConfig(provider="azure_openai", model="deployment")

    with pytest.raises(ValueError, match="API key is required"):
        create_ai_provider(config, {})
    with pytest.raises(ValueError, match="endpoint is required"):
        create_ai_provider(config, {"AZURE_OPENAI_API_KEY": "secret"})


def test_remote_http_endpoints_are_rejected():
    with pytest.raises(ValueError, match="HTTPS"):
        OllamaProvider(model="model", endpoint="http://ollama.example.com")


def test_docker_host_ollama_endpoint_is_allowed_only_for_local_provider():
    provider = OllamaProvider(model="model", endpoint="http://host.docker.internal:11434")
    assert provider.endpoint == "http://host.docker.internal:11434"
    asyncio.run(provider.aclose())

    with pytest.raises(ValueError, match="HTTPS"):
        OpenAIChatProvider(
            model="model",
            endpoint="http://host.docker.internal:1234",
            api_key=SecretStr("test-key-never-print"),
        )


def test_provider_errors_do_not_disclose_response_body():
    async def handler(request: httpx.Request):
        return httpx.Response(500, text="private database detail")

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OllamaProvider(model="model", client=client)
        try:
            with pytest.raises(AIProviderError) as error:
                await provider.complete([{"role": "user", "content": "hello"}])
            assert "private database detail" not in str(error.value)
        finally:
            await client.aclose()

    asyncio.run(run())
