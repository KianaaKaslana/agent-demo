"""Persistent browser conversations and streamed response coordination."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from .core import ChatAgent
from .llm import LLMClient
from .mcp_client import MCPToolBridge, load_server_configs
from .portrait_reference import PortraitUnavailable, resolve_portrait
from .settings import Settings
from .web_images import IMAGE_TOOL, WebImages, image_data_url


logger = logging.getLogger(__name__)
loop_logger = logging.getLogger("uvicorn.error.agent_loop")

IMAGE_REQUEST = re.compile(
    r"^(?:(?:能不能|可以|麻烦|请|帮我|给我|为我|直接)\s*)*"
    r"(?:画[^。！？?\n]{0,40}(?:图片|图像|插画|海报|头像|壁纸|封面|人像|肖像|画像|人物|角色|图标|贴纸|照片)"
    r"|生图|(?:生成|绘制|制作|创建|做)"
    r"(?:\s*(?:一|两|三|几|\d+)\s*[张幅]\s*(?!\s|[表单票卡])"
    r"|[^。！？?\n]{0,48}(?:图片|图像|插画|海报|头像|壁纸|封面|人像|肖像|画像|人物|角色|图标|贴纸|照片)))"
    r"|^(?:please\s+)?(?:draw|generate|create)\s+(?:me\s+)?"
    r"(?:an?\s+)?(?:image|portrait|illustration|picture|poster)\b",
    re.IGNORECASE,
)
EDIT_REQUEST = re.compile(
    r"^(?:(?:请|帮我|给我|麻烦)\s*)*"
    r"(?:修图|去背景|换背景|改背景|抠图|给(?:这|该|附)图上色|"
    r"(?:修改|编辑|重绘|裁剪|去除|移除|美化|调整)(?:这|该|附|图片|背景)|"
    r"(?:把|将)[^。！？?\n]{1,36}(?:改成|换成|去掉|删掉|变成|调成|裁成))"
    r"|^(?:please\s+)?(?:edit|crop|redraw)\s+(?:this|the)\s+(?:image|photo|picture)\b",
    re.IGNORECASE,
)


class ImageGenerationError(RuntimeError):
    """A Web image request failed before an image could be shown."""


class SessionNotFoundError(KeyError):
    """Raised when a browser references an unknown session."""


class SessionBusyError(RuntimeError):
    """Raised when a browser starts a second request during generation."""


@dataclass
class TokenUsage:
    calls: int = 0
    reported: int = 0
    prompt: int = 0
    completion: int = 0

    def add(self, usage: Any) -> None:
        self.calls += 1
        if usage is not None:
            self.reported += 1
            self.prompt += usage.prompt_tokens
            self.completion += usage.completion_tokens

    def merged(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            self.calls + other.calls,
            self.reported + other.reported,
            self.prompt + other.prompt,
            self.completion + other.completion,
        )


@dataclass
class SessionState:
    agent: ChatAgent
    title: str = "新对话"
    created_at: str = ""
    updated_at: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    turn_usage: TokenUsage = field(default_factory=TokenUsage)
    session_usage: TokenUsage = field(default_factory=TokenUsage)
    last_prompt_tokens: int | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None


class WebSessionManager:
    """Keep each browser conversation in memory and persist it in SQLite."""

    def __init__(
        self,
        settings: Settings,
        database_path: Path | None = None,
    ) -> None:
        self._settings = settings
        project_root = Path(__file__).resolve().parent.parent
        self._mcp_configs = load_server_configs(project_root / "mcp_servers.json")
        self._llm = LLMClient(settings)
        self._mcp = MCPToolBridge(self._mcp_configs)
        self._reference_lock = asyncio.Lock()
        self._database_path = database_path or project_root / ".data" / "conversations.sqlite3"
        output_dir = next(
            (config.env.get("IMAGE_OUTPUT_DIR", "./output")
             for config in self._mcp_configs if config.name == "mcp-image"),
            "./.data/generated-images",
        )
        self.images = WebImages(self._database_path.parent / "chat-images", project_root / output_dir)
        self._sessions: dict[str, SessionState] = {}
        self._initialize_store()

    async def startup(self) -> None:
        await self._mcp.__aenter__()

    async def cleanup(self) -> None:
        tasks = [state.task for state in self._sessions.values() if state.task]
        for task in tasks:
            if task and not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._mcp.__aexit__(None, None, None)
        await self._llm.close()

    def _initialize_store(self) -> None:
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._database_path)) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    messages_json TEXT NOT NULL
                )
                """
            )
            connection.commit()
            rows = connection.execute(
                """
                SELECT session_id, title, created_at, updated_at, messages_json
                FROM conversations
                ORDER BY updated_at DESC
                """
            ).fetchall()

        for session_id, title, created_at, updated_at, messages_json in rows:
            try:
                saved = json.loads(messages_json)
            except json.JSONDecodeError:
                saved = []
            if not isinstance(saved, dict):
                saved = {"messages": saved if isinstance(saved, list) else []}

            agent = self._new_agent()
            messages = saved.get("messages", [])
            if "transcript" in saved:
                agent.restore_transcript(saved["transcript"])
            else:
                agent.restore_history(messages)
            self._sessions[session_id] = SessionState(
                agent=agent,
                title=title,
                created_at=created_at,
                updated_at=updated_at,
                messages=messages,
                turn_usage=TokenUsage(**saved.get("turn_usage", {})),
                session_usage=TokenUsage(**saved.get("session_usage", {})),
                last_prompt_tokens=saved.get("last_prompt_tokens"),
            )

    def _new_agent(self) -> ChatAgent:
        return ChatAgent(
            self._llm, system_prompt=self._settings.system_prompt, loop_logger=loop_logger
        )

    def _save_session(self, session_id: str, state: SessionState) -> None:
        messages_json = json.dumps({
            "messages": state.messages,
            "transcript": state.agent.transcript,
            "turn_usage": asdict(state.turn_usage),
            "session_usage": asdict(state.session_usage),
            "last_prompt_tokens": state.last_prompt_tokens,
        }, ensure_ascii=False)
        with closing(sqlite3.connect(self._database_path, timeout=10)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO conversations
                        (session_id, title, created_at, updated_at, messages_json)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        title = excluded.title,
                        updated_at = excluded.updated_at,
                        messages_json = excluded.messages_json
                    """,
                    (
                        session_id,
                        state.title,
                        state.created_at,
                        state.updated_at,
                        messages_json,
                    ),
                )

    async def create_session(self) -> str:
        session_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        state = SessionState(
            agent=self._new_agent(),
            created_at=now,
            updated_at=now,
        )
        self._save_session(session_id, state)
        self._sessions[session_id] = state
        return session_id

    def list_sessions(self) -> list[dict[str, str]]:
        return [
            {
                "session_id": session_id,
                "title": state.title,
                "created_at": state.created_at,
                "updated_at": state.updated_at,
            }
            for session_id, state in sorted(
                self._sessions.items(),
                key=lambda item: item[1].updated_at,
                reverse=True,
            )
        ]

    def get_session(self, session_id: str) -> dict[str, object]:
        state = self.require_session(session_id)
        return {
            "session_id": session_id,
            "title": state.title,
            "messages": state.messages,
            "metrics": self._metrics(state),
        }

    def require_session(self, session_id: str) -> SessionState:
        state = self._sessions.get(session_id)
        if state is None:
            raise SessionNotFoundError(session_id)
        return state

    @property
    def image_enabled(self) -> bool:
        return any(tool["function"]["name"] == IMAGE_TOOL for tool in self._mcp.tools)

    @property
    def image_search_enabled(self) -> bool:
        return (
            self._mcp.has_tool("playwright__browser_navigate")
            and self._mcp.has_tool("playwright__browser_evaluate")
        )

    def _metrics(self, state: SessionState, context_bytes: int | None = None) -> dict[str, Any]:
        return {
            "context_bytes": (
                state.agent.context_bytes(self._mcp.tools)
                if context_bytes is None else context_bytes
            ),
            "last_prompt_tokens": state.last_prompt_tokens,
            "turn": asdict(state.turn_usage),
            "session": asdict(state.session_usage),
        }

    async def reset_session(self, session_id: str) -> None:
        state = self.require_session(session_id)
        if state.lock.locked():
            raise SessionBusyError("This session is still generating a response.")
        reset = SessionState(
            agent=self._new_agent(),
            created_at=state.created_at,
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        self._save_session(session_id, reset)
        self._sessions[session_id] = reset

    async def delete_session(self, session_id: str) -> None:
        state = self._sessions.get(session_id)
        if state is None:
            return
        if state.task and not state.task.done():
            state.task.cancel()
            await asyncio.gather(state.task, return_exceptions=True)
        self._sessions.pop(session_id, None)
        with closing(sqlite3.connect(self._database_path, timeout=10)) as connection:
            with connection:
                connection.execute(
                    "DELETE FROM conversations WHERE session_id = ?",
                    (session_id,),
                )

    async def start_chat(
        self,
        session_id: str,
        user_input: str,
        image_ids: list[str] | None = None,
        *,
        image_mode: bool = False,
    ) -> AsyncIterator[tuple[str, Any]]:
        """Start a response and return an event iterator after acquiring its lock."""
        state = self.require_session(session_id)
        if state.lock.locked():
            raise SessionBusyError("This session is already generating a response.")
        references = [self.images.find(session_id, image_id) for image_id in (image_ids or [])]
        prompt = user_input.strip()
        direct_image = (
            image_mode
            or bool(IMAGE_REQUEST.match(prompt))
            or bool(references and EDIT_REQUEST.match(prompt))
        )
        visual_question = bool(references) and not direct_image
        if direct_image and not self.image_enabled:
            raise ValueError("图片 MCP 未连接，无法生成或编辑图片")
        await state.lock.acquire()

        events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        generated: list[dict[str, str]] = []
        reference_images: list[dict[str, str]] = []
        usage = TokenUsage()
        last_prompt_tokens = None
        review_needed = "图片已生成。模型后续回复中断，请在下方查看图片。"

        def on_token(token: str) -> None:
            events.put_nowait(("token", token))

        def on_usage(context_bytes: int, reported: Any) -> None:
            nonlocal last_prompt_tokens
            last_prompt_tokens = reported.prompt_tokens if reported is not None else None
            usage.add(reported)
            draft = replace(
                state, turn_usage=usage, session_usage=state.session_usage.merged(usage),
                last_prompt_tokens=last_prompt_tokens,
            )
            events.put_nowait(("metrics", self._metrics(draft, context_bytes)))

        async def call_tool(name: str, arguments: dict[str, Any]) -> str:
            if name != IMAGE_TOOL:
                if name.startswith("playwright__"):
                    async with self._reference_lock:
                        return await self._mcp.call_tool(name, arguments)
                return await self._mcp.call_tool(name, arguments)

            stem = uuid.uuid4().hex
            arguments = {**arguments, "fileName": stem + ".png"}
            arguments.pop("inputImagePaths", None)
            temporary_reference = None
            if references:
                arguments["inputImagePaths"] = [str(path) for path in references]
            else:
                events.put_nowait(("status", "reference"))
                portrait = await resolve_portrait(
                    self._llm, prompt, on_usage, self._mcp, self._reference_lock
                )
                if portrait is not None:
                    try:
                        temporary_reference = self.images.save(session_id, portrait.data)
                    except ValueError as exc:
                        raise PortraitUnavailable("找到人物图片，但参考图无法读取，本轮没有生成图片。") from exc
                    arguments["inputImagePaths"] = [str(temporary_reference)]
                    arguments["prompt"] += (
                        "\nUse the reference for the subject's recognizable appearance only. "
                        "Follow the requested scene, style and composition."
                    )
                    reference_images.append({
                        **self.images.describe(session_id, temporary_reference),
                        "title": portrait.title,
                        "source": portrait.source,
                    })
            try:
                events.put_nowait(("status", "image"))
                result = await self._mcp.call_tool(name, arguments)
            except BaseException:
                if temporary_reference is not None:
                    temporary_reference.unlink(missing_ok=True)
                    reference_images.clear()
                raise
            if result.startswith("MCP tool error:"):
                if temporary_reference is not None:
                    temporary_reference.unlink(missing_ok=True)
                    reference_images.clear()
                detail = "图片生成失败，请检查图片中转站的模型和 API Key"
                try:
                    raw_status = json.loads(result.removeprefix("MCP tool error:"))["error"]["details"]["statusCode"]
                except (ValueError, KeyError, TypeError):
                    raw_status = None
                if type(raw_status) is int and 400 <= raw_status <= 599:
                    detail += f"（HTTP {raw_status}）"
                raise ImageGenerationError(detail)
            try:
                resource_uri = json.loads(result)["resource"]["uri"]
                path = await asyncio.to_thread(
                    self.images.import_result, session_id, stem, resource_uri
                )
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                if temporary_reference is not None:
                    temporary_reference.unlink(missing_ok=True)
                    reference_images.clear()
                logger.warning("Could not import the image returned by MCP.", exc_info=True)
                raise ImageGenerationError("图片已生成，网页读取图片文件失败") from None
            generated.append(self.images.describe(session_id, path))
            return "图片已生成，网页会自动在本条回复显示原图和下载按钮。无需输出文件路径。"

        async def run_agent() -> None:
            checkpoint = state.agent.transcript
            try:
                if direct_image:
                    try:
                        await call_tool(IMAGE_TOOL, {"prompt": prompt})
                        reply = "图片已编辑。" if references else "图片已生成。"
                    except PortraitUnavailable as exc:
                        reply = str(exc)
                    state.agent.restore_history([
                        {"role": "user", "content": user_input.strip()},
                        {"role": "assistant", "content": reply},
                    ])
                else:
                    try:
                        image_urls = (
                            await asyncio.to_thread(lambda: [image_data_url(path) for path in references])
                            if visual_question else []
                        )
                        reply = await state.agent.run(
                            user_input, self._mcp, on_token=on_token, on_usage=on_usage,
                            on_status=lambda phase: events.put_nowait(("status", phase)),
                            call_tool=call_tool, image_urls=image_urls,
                            excluded_tools=(IMAGE_TOOL,) if visual_question else (),
                        )
                    except PortraitUnavailable as exc:
                        reply = str(exc)
                        state.agent.restore_history([
                            {"role": "user", "content": prompt},
                            {"role": "assistant", "content": reply},
                        ])
                    except Exception:
                        if not generated:
                            raise
                        logger.exception("The model turn failed after generating an image.")
                        reply = review_needed
                        state.agent.restore_history([
                            {"role": "user", "content": user_input},
                            {"role": "assistant", "content": reply},
                        ])

                messages = state.messages + [
                    {
                        "role": "user", "content": user_input.strip(),
                        "images": [self.images.describe(session_id, path) for path in references],
                    },
                    {"role": "assistant", "content": reply, "images": generated},
                ]
                if reference_images and generated:
                    messages[-1]["references"] = reference_images
                    portrait = reference_images[0]
                    reply += f"\n\n人物参考图：[查看来源]({portrait['source']})。"
                    messages[-1]["content"] = reply
                title = state.title
                if not state.messages:
                    first_line = " ".join(user_input.split())
                    title = first_line[:36] + ("…" if len(first_line) > 36 else "")
                updated = replace(
                    state,
                    title=title,
                    updated_at=datetime.now(timezone.utc).isoformat(),
                    messages=messages,
                    turn_usage=usage,
                    session_usage=state.session_usage.merged(usage),
                    last_prompt_tokens=last_prompt_tokens,
                )
                self._save_session(session_id, updated)
                self._sessions[session_id] = updated
                for image in generated:
                    events.put_nowait(("image", image))
                events.put_nowait(("metrics", self._metrics(updated)))
                events.put_nowait(("done", reply))
            except asyncio.CancelledError:
                state.agent.restore_transcript(checkpoint)
                raise
            except ImageGenerationError as exc:
                state.agent.restore_transcript(checkpoint)
                events.put_nowait(("metrics", self._metrics(state)))
                events.put_nowait(("error", str(exc)))
            except Exception as exc:
                state.agent.restore_transcript(checkpoint)
                logger.exception("Web agent turn failed.")
                status = getattr(exc, "status_code", None)
                if visual_question and status in {400, 415, 422}:
                    detail = f"聊天中转站拒绝了图片输入（HTTP {status}），请检查 LLM_MODEL 是否支持看图"
                elif isinstance(status, int):
                    detail = f"中转站请求失败（HTTP {status}）"
                else:
                    detail = "本轮回复失败，请查看服务日志"
                events.put_nowait(("metrics", self._metrics(state)))
                events.put_nowait(("error", detail))

        task = asyncio.create_task(run_agent())
        state.task = task

        async def event_stream() -> AsyncIterator[tuple[str, Any]]:
            try:
                while True:
                    event = await events.get()
                    yield event
                    if event[0] in {"done", "error"}:
                        break
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self._sessions.get(session_id, state).task = None
                state.lock.release()

        return event_stream()
