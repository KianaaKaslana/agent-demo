"""Core agent loop and conversation state."""

from collections.abc import Callable
from typing import Any

from .llm import LLMClient
from .mcp_client import MCPToolBridge


class ChatAgent:
    """A minimal conversational agent backed by an LLM."""

    def __init__(self, llm: LLMClient, system_prompt: str | None = None) -> None:
        self._llm = llm
        self._messages: list[dict[str, Any]] = []
        if system_prompt:
            self._messages.append({"role": "system", "content": system_prompt})

    async def run(
        self,
        user_input: str,
        mcp: MCPToolBridge | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        text = user_input.strip()
        if not text:
            reply = "请输入一些内容。"
            if on_token:
                on_token(reply)
            return reply

        original_length = len(self._messages)
        self._messages.append({"role": "user", "content": text})
        try:
            for _ in range(8):
                content, tool_calls = self._stream_response(
                    self._messages,
                    tools=mcp.tools if mcp and mcp.tools else None,
                    on_token=on_token,
                )
                if not tool_calls:
                    self._messages.append(
                        {"role": "assistant", "content": content}
                    )
                    return content

                self._messages.append(
                    self._assistant_tool_message(content, tool_calls)
                )
                if mcp is None:
                    raise RuntimeError(
                        "The LLM requested tools but no MCP server is connected."
                    )

                for tool_call in tool_calls:
                    arguments = MCPToolBridge.parse_arguments(
                        tool_call["function"]["arguments"]
                    )
                    result = await mcp.call_tool(
                        tool_call["function"]["name"],
                        arguments,
                    )
                    self._messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call["id"],
                            "content": result,
                        }
                    )
            raise RuntimeError(
                "The agent exceeded the maximum of 8 MCP tool-call rounds."
            )
        except Exception:
            del self._messages[original_length:]
            raise

    def _stream_response(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        on_token: Callable[[str], None] | None,
    ) -> tuple[str, list[dict[str, Any]]]:
        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}

        for chunk in self._llm.stream_chat(messages, tools=tools):
            if not chunk.choices:
                continue

            delta = chunk.choices[0].delta
            if delta.content:
                content_parts.append(delta.content)
                if on_token:
                    on_token(delta.content)

            for call_delta in delta.tool_calls or []:
                call = tool_calls.setdefault(
                    call_delta.index,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if call_delta.id:
                    call["id"] = call_delta.id
                if call_delta.type:
                    call["type"] = call_delta.type

                function_delta = call_delta.function
                if function_delta and function_delta.name:
                    call["function"]["name"] += function_delta.name
                if function_delta and function_delta.arguments:
                    call["function"]["arguments"] += function_delta.arguments

        ordered_tool_calls = [tool_calls[index] for index in sorted(tool_calls)]
        return "".join(content_parts), ordered_tool_calls

    @staticmethod
    def _assistant_tool_message(
        content: str,
        tool_calls: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": content or None,
            "tool_calls": tool_calls,
        }
