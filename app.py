"""Command-line entry point for the demo agent."""

import asyncio
import logging
from pathlib import Path

from agent import ChatAgent
from agent.llm import LLMClient
from agent.mcp_client import MCPToolBridge, load_server_configs
from agent.settings import Settings


async def run_cli(settings: Settings) -> None:
    configs = load_server_configs(Path("mcp_servers.json"))
    async with MCPToolBridge(configs) as mcp:
        llm = LLMClient(settings)
        agent = ChatAgent(
            llm,
            system_prompt=settings.system_prompt,
        )
        try:
            if mcp.tools:
                print(f"Agent 已启动，已连接 {len(mcp.tools)} 个 MCP 工具，输入 exit 退出。")
            else:
                print("Agent 已启动，未配置 MCP 工具，输入 exit 退出。")

            while True:
                try:
                    user_input = input("你：").strip()
                except EOFError:
                    break

                if user_input.lower() in {"exit", "quit", "q"}:
                    break

                print("Agent：", end="", flush=True)
                try:
                    await agent.run(
                        user_input,
                        mcp,
                        on_token=lambda token: print(token, end="", flush=True),
                    )
                except Exception as exc:
                    print()
                    print(f"请求失败：{exc}")
                else:
                    print()
        finally:
            await llm.close()


def main() -> None:
    logging.basicConfig()
    logging.getLogger("agent.core").setLevel(logging.INFO)
    try:
        settings = Settings.from_env()
        asyncio.run(run_cli(settings))
    except ValueError as exc:
        print(f"配置错误：{exc}")
    except Exception as exc:
        print(f"启动失败：{exc}")


if __name__ == "__main__":
    main()
