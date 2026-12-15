"""Command-line entry point for the demo agent."""

from agent import ChatAgent
from agent.llm import LLMClient
from agent.settings import Settings


def main() -> None:
    try:
        settings = Settings.from_env()
        agent = ChatAgent(
            LLMClient(settings),
            system_prompt=settings.system_prompt,
        )
    except ValueError as exc:
        print(f"配置错误：{exc}")
        return

    print("Agent 已启动，输入 exit 退出。")
    while True:
        try:
            user_input = input("你：").strip()
        except EOFError:
            break

        if user_input.lower() in {"exit", "quit", "q"}:
            break

        try:
            print(f"Agent：{agent.run(user_input)}")
        except Exception as exc:
            print(f"请求失败：{exc}")


if __name__ == "__main__":
    main()
