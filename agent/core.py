"""Core agent loop and conversation state."""

import json
from typing import Any

from .llm import LLMClient
from .mcp_client import MCPToolBridge


class ChatAgent:
    """A minimal conversational agent backed by an LLM."""

    def __init__(self, llm: LLMClient, system_prompt: str | None = None) -> None:
        self._llm = llm
        self._messages: list[dict[str, str]] = []
        if system_prompt:
            self._messages.append({"role": "system", "content": system_prompt})

    async def run(self, user_input: str, mcp: MCPToolBridge | None = None) -> str:
        text = user_input.strip()
        if not text:
            return "请输入一些内容。"

        original_length = len(self._messages)
        self._messages.append({"role": "user", "content": text})
        try:
            for _ in range(8):
                response = self._llm.chat(
                    self._messages,
                    tools=mcp.tools if mcp and mcp.tools else None,
                )
                tool_calls = response.tool_calls or []
                if not tool_calls:
                    reply = response.content or ""
                    self._messages.append({"role": "assistant", "content": reply})
                    return reply

                self._messages.append(self._assistant_tool_message(response))
                if mcp is None:
                    raise RuntimeError(
                        "The LLM requested tools but no MCP server is connected."
                    )

                for tool_call in tool_calls:
                    arguments = MCPToolBridge.parse_arguments(
                        tool_call.function.arguments
                    )
                    result = await mcp.call_tool(tool_call.function.name, arguments)
                    self._messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": result,
                        }
                    )
            raise RuntimeError(
                "The agent exceeded the maximum of 8 MCP tool-call rounds."
            )
        except Exception:
            del self._messages[original_length:]
            raise

    @staticmethod
    def _assistant_tool_message(response: Any) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": response.content,
            "tool_calls": [
                call.model_dump(exclude_none=True)
                for call in response.tool_calls
            ],
        }
