"""Local-first chat model adapters with secret-safe configuration handling."""

import os
from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import httpx
from pydantic import SecretStr

from app.core.config import AIConfig


class AIProviderError(RuntimeError):
    """A provider failed without exposing response bodies or credentials."""


class ChatProvider(Protocol):
    async def complete(self, messages: Sequence[dict[str, str]]) -> str: ...

    async def aclose(self) -> None: ...


def _require_safe_endpoint(
    endpoint: str,
    allow_local_http: bool = True,
    allow_host_docker_internal: bool = False,
) -> str:
    parsed = urlparse(endpoint)
    is_loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    is_docker_host = allow_host_docker_internal and parsed.hostname == "host.docker.internal"
    if parsed.scheme != "https" and not (
        allow_local_http
        and (is_loopback or is_docker_host)
        and parsed.scheme == "http"
    ):
        raise ValueError("AI provider endpoints must use HTTPS, except for loopback development services.")
    if not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("AI provider endpoint is invalid.")
    return endpoint.rstrip("/")


class MockAIProvider:
    """Explicit test double; never invent SQL or pretend to answer."""

    last_token_count: int | None = 0

    async def complete(self, messages: Sequence[dict[str, str]]) -> str:
        del messages
        raise AIProviderError("Mock AI is a test-only provider and cannot answer questions.")

    async def aclose(self) -> None:
        return None


class OllamaProvider:
    def __init__(
        self,
        model: str,
        endpoint: str = "http://127.0.0.1:11434",
        temperature: float = 0.0,
        max_tokens: int = 2000,
        timeout_seconds: int = 60,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self.last_token_count: int | None = None
        self.endpoint = _require_safe_endpoint(
            endpoint,
            allow_local_http=True,
            allow_host_docker_internal=True,
        )
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def complete(self, messages: Sequence[dict[str, str]]) -> str:
        self.last_token_count = None
        try:
            response = await self.client.post(
                f"{self.endpoint}/api/chat",
                json={
                    "model": self.model,
                    "messages": list(messages),
                    "stream": False,
                    "options": {
                        "temperature": self.temperature,
                        "num_predict": self.max_tokens,
                    },
                },
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise TypeError("Invalid Ollama response.")
            content = payload["message"]["content"]
            prompt_tokens = payload.get("prompt_eval_count")
            completion_tokens = payload.get("eval_count")
            if (
                isinstance(prompt_tokens, int)
                and not isinstance(prompt_tokens, bool)
                and prompt_tokens >= 0
                and isinstance(completion_tokens, int)
                and not isinstance(completion_tokens, bool)
                and completion_tokens >= 0
            ):
                self.last_token_count = prompt_tokens + completion_tokens
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise AIProviderError("Local Ollama request failed.") from exc
        if not isinstance(content, str) or not content.strip():
            raise AIProviderError("Local Ollama returned an empty response.")
        return content.strip()

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()


class OpenAIChatProvider:
    def __init__(
        self,
        model: str,
        endpoint: str,
        api_key: SecretStr,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        timeout_seconds: int = 60,
        azure: bool = False,
        api_version: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self.last_token_count: int | None = None
        self.endpoint = _require_safe_endpoint(endpoint, allow_local_http=not azure)
        self.api_key = api_key
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.azure = azure
        self.api_version = api_version
        self.client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    def _request(self) -> tuple[str, dict[str, str]]:
        if self.azure:
            headers = {"api-key": self.api_key.get_secret_value()}
            if self.api_version:
                url = (
                    f"{self.endpoint}/openai/deployments/{quote(self.model, safe='')}"
                    f"/chat/completions?api-version={quote(self.api_version, safe='')}"
                )
            else:
                url = f"{self.endpoint}/openai/v1/chat/completions"
        else:
            headers = {"Authorization": f"Bearer {self.api_key.get_secret_value()}"}
            url = f"{self.endpoint}/chat/completions"
        return url, {**headers, "Content-Type": "application/json"}

    async def complete(self, messages: Sequence[dict[str, str]]) -> str:
        self.last_token_count = None
        url, headers = self._request()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            # OpenAI's current Chat Completions models require
            # max_completion_tokens. Azure deployments retain max_tokens for
            # compatibility with existing configured deployments.
            ("max_tokens" if self.azure else "max_completion_tokens"): self.max_tokens,
        }
        # Reasoning model families require their default sampling temperature.
        # Sending temperature=0 is rejected by the API for these models.
        if not self.model.casefold().startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")):
            payload["temperature"] = self.temperature
        if self.azure and self.api_version:
            payload.pop("model")
        try:
            response = await self.client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                raise TypeError("Invalid chat response.")
            content = body["choices"][0]["message"]["content"]
            usage = body.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
            if (
                isinstance(prompt_tokens, int)
                and not isinstance(prompt_tokens, bool)
                and prompt_tokens >= 0
                and isinstance(completion_tokens, int)
                and not isinstance(completion_tokens, bool)
                and completion_tokens >= 0
            ):
                self.last_token_count = prompt_tokens + completion_tokens
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            provider = "Azure OpenAI" if self.azure else "OpenAI"
            raise AIProviderError(f"{provider} request failed.") from exc
        if not isinstance(content, str) or not content.strip():
            raise AIProviderError("Chat provider returned an empty response.")
        return content.strip()

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()


def create_ai_provider(
    config: AIConfig,
    environ: Mapping[str, str] | None = None,
) -> ChatProvider:
    """Create the configured provider without making a network request."""

    environment = os.environ if environ is None else environ
    selected = environment.get("AI_PROVIDER", config.provider).strip().lower()
    model_env = {
        "ollama": "OLLAMA_MODEL",
        "openai": "OPENAI_MODEL",
        "azure_openai": "AZURE_OPENAI_DEPLOYMENT",
    }.get(selected)
    model = environment.get(model_env, config.model) if model_env else config.model

    if selected == "mock":
        return MockAIProvider()
    if selected == "ollama":
        return OllamaProvider(
            model=model,
            endpoint=config.endpoint or environment.get("OLLAMA_HOST", "http://127.0.0.1:11434"),
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            timeout_seconds=config.request_timeout_seconds,
        )
    if selected not in {"openai", "azure_openai"}:
        raise ValueError("Unsupported AI provider.")

    env_key_name = config.api_key_env or (
        "AZURE_OPENAI_API_KEY" if selected == "azure_openai" else "OPENAI_API_KEY"
    )
    api_key = config.api_key or (
        SecretStr(environment[env_key_name]) if environment.get(env_key_name) else None
    )
    if api_key is None:
        raise ValueError(f"AI API key is required through {env_key_name}.")

    if selected == "azure_openai":
        endpoint = config.endpoint or environment.get("AZURE_OPENAI_ENDPOINT")
        if not endpoint:
            raise ValueError("Azure OpenAI endpoint is required.")
    else:
        endpoint = config.endpoint or environment.get(
            "OPENAI_BASE_URL", "https://api.openai.com/v1"
        )

    return OpenAIChatProvider(
        model=model,
        endpoint=endpoint,
        api_key=api_key,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        timeout_seconds=config.request_timeout_seconds,
        azure=selected == "azure_openai",
        api_version=config.api_version,
    )
