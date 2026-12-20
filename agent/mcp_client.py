"""Connect to local MCP servers over stdio and expose their tools."""

from contextlib import AsyncExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str
    args: list[str]
    env: dict[str, str]
    disabled_tools: set[str] | None = None


def load_server_configs(path: Path) -> list[MCPServerConfig]:
    if not path.exists():
        return []

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("MCP config must be a JSON object keyed by server name.")

    configs = []
    for name, item in data.items():
        if not isinstance(item, dict):
            raise ValueError(f"MCP server '{name}' must be a JSON object.")

        enabled_if_env = item.get("enabled_if_env")
        if enabled_if_env is not None:
            if not isinstance(enabled_if_env, str) or not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*", enabled_if_env
            ):
                raise ValueError(f"MCP server '{name}' needs a valid enabled_if_env name.")
            if not os.getenv(enabled_if_env, "").strip():
                continue

        command = item.get("command")
        args = item.get("args", [])
        env = item.get("env", {})
        disabled_tools = item.get("disabled_tools", [])
        if not isinstance(command, str) or not command:
            raise ValueError(f"MCP server '{name}' needs a command string.")
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            raise ValueError(f"MCP server '{name}' args must be a list of strings.")
        if not isinstance(env, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in env.items()
        ):
            raise ValueError(f"MCP server '{name}' env must contain string values.")
        if not isinstance(disabled_tools, list) or not all(
            isinstance(tool, str) and tool for tool in disabled_tools
        ):
            raise ValueError(f"MCP server '{name}' disabled_tools must be a list of tool names.")

        configs.append(
            MCPServerConfig(
                name=name,
                command=_expand_environment(command),
                args=[_expand_environment(arg) for arg in args],
                env={key: _expand_environment(value) for key, value in env.items()},
                disabled_tools=set(disabled_tools),
            )
        )
    return configs


def _expand_environment(value: str) -> str:
    expanded = os.path.expandvars(value)
    missing = re.search(
        r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|%([A-Za-z_][A-Za-z0-9_]*)%",
        expanded,
    )
    if missing:
        variable = missing.group(1) or missing.group(2)
        raise ValueError(
            f"Set the '{variable}' environment variable before starting the agent."
        )
    return expanded


class MCPToolBridge:
    """Manage stdio MCP sessions and translate them to LLM tool calls."""

    def __init__(self, configs: list[MCPServerConfig]) -> None:
        self._configs = configs
        self._stack = AsyncExitStack()
        self._tool_map: dict[str, tuple[ClientSession, str]] = {}
        self._openai_tools: list[dict[str, Any]] = []

    async def __aenter__(self) -> "MCPToolBridge":
        await self._stack.__aenter__()
        try:
            for config in self._configs:
                await self._connect(config)
        except Exception:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        await self._stack.__aexit__(exc_type, exc, traceback)

    @property
    def tools(self) -> list[dict[str, Any]]:
        return self._openai_tools

    def has_tool(self, name: str) -> bool:
        return name in self._tool_map

    async def _connect(self, config: MCPServerConfig) -> None:
        project_dir = Path(__file__).resolve().parent.parent
        command_path = Path(config.command)
        command = config.command
        if not command_path.is_absolute() and ("/" in command or "\\" in command):
            command = str(project_dir / command_path)

        server_params = StdioServerParameters(
            command=command,
            args=config.args,
            env=config.env,
            cwd=str(project_dir),
        )
        read_stream, write_stream = await self._stack.enter_async_context(
            stdio_client(server_params)
        )
        session = await self._stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )
        await session.initialize()

        response = await session.list_tools()
        for tool in response.tools:
            if config.disabled_tools and tool.name in config.disabled_tools:
                continue
            function_name = self._function_name(config.name, tool.name)
            if function_name in self._tool_map:
                raise ValueError(f"Duplicate MCP tool name '{function_name}'.")

            self._tool_map[function_name] = (session, tool.name)
            self._openai_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": function_name,
                        "description": tool.description or tool.name,
                        "parameters": tool.inputSchema,
                    },
                }
            )

    @staticmethod
    def _function_name(server_name: str, tool_name: str) -> str:
        name = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{server_name}__{tool_name}")
        if len(name) > 64:
            raise ValueError(f"MCP tool name '{name}' exceeds 64 characters.")
        return name

    async def call_tool(self, function_name: str, arguments: dict[str, Any]) -> str:
        session, tool_name = self._tool_map[function_name]
        result = await session.call_tool(tool_name, arguments)
        text_parts = [
            item.text
            for item in result.content
            if getattr(item, "type", None) == "text"
        ]
        output = "\n".join(text_parts) or "(MCP tool returned no text content.)"
        if result.isError:
            return f"MCP tool error: {output}"
        return output

    @staticmethod
    def parse_arguments(raw_arguments: str) -> dict[str, Any]:
        arguments = json.loads(raw_arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("MCP tool arguments must be a JSON object.")
        return arguments
