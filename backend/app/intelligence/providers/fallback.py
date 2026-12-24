"""Fallback LLM provider adapter.

Chains a primary LLM provider with a fallback LLM provider.
If the primary provider fails due to rate limits (429, 413 ITPM), timeouts,
or upstream server errors, requests are automatically routed to the fallback provider.
"""

import asyncio
import logging
from typing import Any

import httpx

from app.intelligence.providers.base import (
    LLMMessage,
    LLMProvider,
    LLMProviderConfig,
    LLMResponse,
)
from app.intelligence.providers.openai_compatible import ProviderRateLimitError

logger = logging.getLogger(__name__)


class FallbackLLMProvider(LLMProvider):
    """LLM provider with automatic failover to a secondary provider."""

    def __init__(self, primary: LLMProvider, fallback: LLMProvider) -> None:
        self._primary = primary
        self._fallback = fallback

    @property
    def provider_name(self) -> str:
        return f"{self._primary.provider_name}+{self._fallback.provider_name}"

    @property
    def supported_models(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                self._primary.supported_models + self._fallback.supported_models
            )
        )

    @property
    def primary(self) -> LLMProvider:
        return self._primary

    @property
    def fallback(self) -> LLMProvider:
        return self._fallback

    async def initialize(self, config: LLMProviderConfig) -> None:
        """Initialize provider. Child providers are typically pre-initialized."""
        pass

    def _should_fallback(self, exc: Exception) -> bool:
        """Fail over only on transient availability/rate-limit errors (never 4xx client errors)."""
        def _is_retryable(err: BaseException) -> bool:
            if isinstance(
                err,
                (
                    ProviderRateLimitError,
                    httpx.TimeoutException,
                    httpx.NetworkError,
                    httpx.RemoteProtocolError,
                    asyncio.TimeoutError,
                ),
            ):
                return True
            if isinstance(err, httpx.HTTPStatusError):
                return err.response.status_code >= 500
            return False

        if _is_retryable(exc):
            return True
        if exc.__cause__ and _is_retryable(exc.__cause__):
            return True
        return False

    async def chat_completion(
        self,
        messages: list[LLMMessage | dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        try:
            return await self._primary.chat_completion(
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as e:
            if not self._should_fallback(e):
                raise
            logger.warning(
                "llm_fallback_triggered primary=%s fallback=%s error_type=%s",
                self._primary.provider_name,
                self._fallback.provider_name,
                type(e).__name__,
            )
            return await self._fallback.chat_completion(
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
            )

    async def structured_completion(
        self,
        messages: list[LLMMessage | dict[str, Any]],
        response_schema: dict[str, Any],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        try:
            return await self._primary.structured_completion(
                messages=messages,
                response_schema=response_schema,
                tools=tools,
                temperature=temperature,
            )
        except Exception as e:
            if not self._should_fallback(e):
                raise
            logger.warning(
                "llm_fallback_triggered primary=%s fallback=%s error_type=%s",
                self._primary.provider_name,
                self._fallback.provider_name,
                type(e).__name__,
            )
            return await self._fallback.structured_completion(
                messages=messages,
                response_schema=response_schema,
                tools=tools,
                temperature=temperature,
            )

    async def close(self) -> None:
        await asyncio.gather(
            self._primary.close(),
            self._fallback.close(),
            return_exceptions=True,
        )
