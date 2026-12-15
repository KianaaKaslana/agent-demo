"""Application configuration loaded from environment variables."""

from dataclasses import dataclass
import os

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Settings required by an OpenAI-compatible LLM endpoint."""

    api_key: str
    base_url: str
    model: str
    system_prompt: str
    temperature: float = 0.7

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()

        api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError(
                "Missing API key. Set LLM_API_KEY in .env or the environment."
            )

        return cls(
            api_key=api_key,
            base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1"),
            model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
            system_prompt=os.getenv(
                "SYSTEM_PROMPT",
                "你是一个简洁、可靠的助手。",
            ),
            temperature=float(os.getenv("LLM_TEMPERATURE", "0.7")),
        )
