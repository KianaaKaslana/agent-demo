"""LLM client for OpenAI-compatible中转站接口。"""

from collections.abc import Iterable
from typing import Any

from openai import OpenAI

from .settings import Settings


class LLMClient:
    """Send chat messages to an OpenAI-compatible endpoint."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
        )

    def chat(
        self,
        messages: Iterable[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        response = self._client.chat.completions.create(
            model=self._settings.model,
            messages=list(messages),
            temperature=self._settings.temperature,
            tools=tools,
        )
        return response.choices[0].message
