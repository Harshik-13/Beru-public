from urllib.parse import urlparse

from app.core.config import settings
from app.intelligence.providers.base import (
    LLMMessage,
    LLMProvider,
    LLMProviderConfig,
    LLMResponse,
    LLMToolCall,
    llm_provider_registry,
)
from app.intelligence.providers.fallback import FallbackLLMProvider
from app.intelligence.providers.mock import MockLLMProvider, create_mock_llm
from app.intelligence.providers.openai_compatible import OpenAICompatibleLLMProvider

# Provider default base URLs
PROVIDER_BASE_URL_DEFAULTS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "ollama": "http://localhost:11434/v1",
    "opencode_zen": "https://opencode.zen/api/v1",
    "openai_compatible": "https://api.openai.com/v1",
}

# Register default providers
llm_provider_registry.register(MockLLMProvider)
llm_provider_registry.register(OpenAICompatibleLLMProvider)


async def _init_single_provider(
    provider_name: str,
    model: str,
    api_key: str,
    base_url: str,
) -> LLMProvider:
    normalized = provider_name.strip().lower()
    if (
        normalized in PROVIDER_BASE_URL_DEFAULTS
        or normalized == "openai_compatible"
    ):
        provider: LLMProvider = OpenAICompatibleLLMProvider()
    else:
        provider_class = llm_provider_registry.get(normalized)
        provider = provider_class()

    resolved_base_url = base_url or PROVIDER_BASE_URL_DEFAULTS.get(
        normalized, "https://api.openai.com/v1"
    )

    await provider.initialize(
        LLMProviderConfig(
            provider_name=normalized,
            model=model,
            config={
                "provider_name": normalized,
                "model": model,
                "api_key": api_key,
                "base_url": resolved_base_url,
                "timeout_seconds": settings.llm_timeout_seconds,
                "max_retries": settings.llm_max_retries,
                "retry_base_delay": settings.llm_retry_base_delay,
            },
        )
    )
    return provider


async def create_llm_provider() -> "LLMProvider | None":
    """Create and initialize the LLM provider based on settings.

    Returns None if the provider is set to "mock" or not configured.
    Supports 'openrouter', 'groq', 'openai', 'nvidia', 'ollama', 'opencode_zen',
    or generic 'openai_compatible'.
    When llm_fallback_provider and llm_fallback_model are configured,
    returns a FallbackLLMProvider chaining primary and fallback providers.
    """
    provider_name = (settings.llm_provider or "").strip().lower()
    if not provider_name or provider_name == "mock":
        return None

    primary = await _init_single_provider(
        provider_name=provider_name,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
    )

    fallback_provider_name = (settings.llm_fallback_provider or "").strip().lower()
    fallback_model = (settings.llm_fallback_model or "").strip()
    if (
        settings.llm_fallback_enabled
        and fallback_provider_name
        and fallback_model
        and fallback_provider_name != "mock"
    ):
        primary_base_url = settings.llm_base_url or PROVIDER_BASE_URL_DEFAULTS.get(
            provider_name, "https://api.openai.com/v1"
        )
        fallback_base_url = (
            settings.llm_fallback_base_url
            or PROVIDER_BASE_URL_DEFAULTS.get(
                fallback_provider_name, "https://api.openai.com/v1"
            )
        )
        primary_host = (urlparse(primary_base_url).hostname or "").lower()
        fallback_host = (urlparse(fallback_base_url).hostname or "").lower()

        if fallback_host != primary_host:
            if not settings.llm_fallback_api_key:
                raise ValueError(
                    "LLM_FALLBACK_API_KEY is required when fallback host differs from primary host"
                )
            fallback_api_key = settings.llm_fallback_api_key
        else:
            fallback_api_key = settings.llm_fallback_api_key or settings.llm_api_key

        fallback = await _init_single_provider(
            provider_name=fallback_provider_name,
            model=fallback_model,
            api_key=fallback_api_key,
            base_url=fallback_base_url,
        )
        return FallbackLLMProvider(primary=primary, fallback=fallback)

    return primary


__all__ = [
    "FallbackLLMProvider",
    "LLMMessage",
    "LLMProvider",
    "LLMProviderConfig",
    "LLMResponse",
    "LLMToolCall",
    "MockLLMProvider",
    "OpenAICompatibleLLMProvider",
    "create_llm_provider",
    "create_mock_llm",
    "llm_provider_registry",
]
