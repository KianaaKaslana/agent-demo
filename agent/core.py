"""Core agent loop and conversation state."""

from collections.abc import Awaitable, Callable, Collection, Sequence
import json
from typing import Any

from .llm import LLMClient
from .mcp_client import MCPToolBridge


class ChatAgent:
    """A conversational agent with streamed LLM and MCP tool responses."""

    def __init__(self, llm: LLMClient, system_prompt: str | None = None) -> None:
        self._llm = llm
        self._messages: list[dict[str, Any]] = []
        if system_prompt:
            self._messages.append({"role": "system", "content": system_prompt})

    @property
    def history(self) -> list[dict[str, str]]:
        """Return the displayable user and assistant conversation history."""
        return [
            {"role": message["role"], "content": message["content"]}
            for message in self._messages
            if message.get("role") in {"user", "assistant"}
            and isinstance(message.get("content"), str)
        ]

    def restore_history(self, messages: list[dict[str, str]]) -> None:
        """Restore persisted user and assistant messages for a web session."""
        self._messages.extend(
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") in {"user", "assistant"}
            and isinstance(message.get("content"), str)
        )

    @property
    def transcript(self) -> list[dict[str, Any]]:
        return [message for message in self._messages if message["role"] != "system"]

    def restore_transcript(self, messages: list[dict[str, Any]]) -> None:
        self._messages = [
            message for message in self._messages if message["role"] == "system"
        ] + messages

    def context_bytes(
        self,
        tools: list[dict[str, Any]] | None,
        messages: list[dict[str, Any]] | None = None,
    ) -> int:
        context = {"messages": self._messages if messages is None else messages, "tools": tools or []}
        return len(json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode())

    async def run(
        self,
        user_input: str,
        mcp: MCPToolBridge | None = None,
        on_token: Callable[[str], None] | None = None,
        *,
        on_status: Callable[[str], None] | None = None,
        on_usage: Callable[[int, Any], None] | None = None,
        call_tool: Callable[[str, dict[str, Any]], Awaitable[str]] | None = None,
        image_urls: Sequence[str] = (),
        excluded_tools: Collection[str] = (),
    ) -> str:
        text = user_input.strip()
        if not text:
            reply = "请输入一些内容。"
            if on_token:
                on_token(reply)
            return reply

        original_length = len(self._messages)
        user_message = {"role": "user", "content": text}
        self._messages.append(user_message)
        vision_message = {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                *({"type": "image_url", "image_url": {"url": url}} for url in image_urls),
            ],
        }
        tools = [
            tool for tool in (mcp.tools if mcp else [])
            if tool["function"]["name"] not in excluded_tools
        ] or None
        try:
            for _ in range(8):
                messages = self._messages
                if image_urls:
                    messages = self._messages.copy()
                    messages[original_length] = vision_message
                context_bytes = self.context_bytes(tools, messages) if on_usage else 0
                if on_status:
                    on_status("thinking")
                content, tool_calls, usage = await self._stream_response(
                    messages,
                    tools=tools,
                    on_token=on_token,
                )
                if on_usage:
                    on_usage(context_bytes, usage)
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

                if on_status:
                    on_status("tool")
                invoke_tool = call_tool or mcp.call_tool
                for tool_call in tool_calls:
                    name = tool_call["function"]["name"]
                    if name in excluded_tools:
                        raise RuntimeError(f"Tool unavailable for this request: {name}")
                    arguments = MCPToolBridge.parse_arguments(
                        tool_call["function"]["arguments"]
                    )
                    result = await invoke_tool(name, arguments)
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
        except BaseException:
            del self._messages[original_length:]
            raise

    async def _stream_response(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        on_token: Callable[[str], None] | None,
    ) -> tuple[str, list[dict[str, Any]], Any]:
        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        usage = None

        async for chunk in self._llm.stream_chat(messages, tools=tools):
            if getattr(chunk, "usage", None) is not None:
                usage = chunk.usage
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
        return "".join(content_parts), ordered_tool_calls, usage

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
