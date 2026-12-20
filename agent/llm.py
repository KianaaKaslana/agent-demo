"""Async LLM client for OpenAI-compatible endpoints."""

from collections.abc import AsyncIterator, Iterable
from typing import Any

from openai import AsyncOpenAI, BadRequestError, UnprocessableEntityError

from .settings import Settings


class LLMClient:
    """Stream chat completions from an OpenAI-compatible endpoint."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
        )

    async def stream_chat(
        self,
        messages: Iterable[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Any]:
        request = {
            "model": self._settings.model,
            "messages": list(messages),
            "temperature": self._settings.temperature,
            "tools": tools,
            "stream": True,
        }
        try:
            stream = await self._client.chat.completions.create(
                **request, stream_options={"include_usage": True}
            )
        except (BadRequestError, UnprocessableEntityError) as exc:
            if not any(key in str(exc).lower() for key in ("stream_options", "include_usage")):
                raise
            stream = await self._client.chat.completions.create(**request)
        async with stream:
            async for chunk in stream:
                yield chunk

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.close()
