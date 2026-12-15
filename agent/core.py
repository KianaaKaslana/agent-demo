"""Core agent loop and conversation state."""

from .llm import LLMClient


class ChatAgent:
    """A minimal conversational agent backed by an LLM."""

    def __init__(self, llm: LLMClient, system_prompt: str | None = None) -> None:
        self._llm = llm
        self._messages: list[dict[str, str]] = []
        if system_prompt:
            self._messages.append({"role": "system", "content": system_prompt})

    def run(self, user_input: str) -> str:
        text = user_input.strip()
        if not text:
            return "请输入一些内容。"

        self._messages.append({"role": "user", "content": text})
        try:
            reply = self._llm.chat(self._messages)
        except Exception:
            self._messages.pop()
            raise

        self._messages.append({"role": "assistant", "content": reply})
        return reply
