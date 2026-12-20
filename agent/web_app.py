"""FastAPI entry point for the local streaming chat UI."""

import asyncio
from contextlib import aclosing, asynccontextmanager
import json
import mimetypes
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .settings import Settings
from .web_images import MAX_REFERENCES, MAX_UPLOAD_BYTES, MEDIA_TYPES
from .web_session import (
    SessionBusyError,
    SessionNotFoundError,
    WebSessionManager,
)


class MessageRequest(BaseModel):
    session_id: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=20_000)
    image_ids: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)
    image_mode: bool = False


class SessionRequest(BaseModel):
    session_id: str = Field(min_length=1)


def create_app() -> FastAPI:
    """Build the FastAPI application and its resource lifecycle."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        manager = WebSessionManager(Settings.from_env())
        await manager.startup()
        app.state.session_manager = manager
        try:
            yield
        finally:
            await manager.cleanup()

    app = FastAPI(title="Agent Demo", lifespan=lifespan)
    static_dir = Path(__file__).resolve().parent.parent / "static"
    mimetypes.add_type("text/javascript", ".js")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    @app.get("/static/web.css")
    async def stylesheet() -> FileResponse:
        return FileResponse(static_dir / "web.css", media_type="text/css")

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/api/health")
    async def health() -> dict[str, str | bool]:
        manager: WebSessionManager = app.state.session_manager
        return {
            "status": "ok",
            "image_enabled": manager.image_enabled,
            "image_search_enabled": manager.image_search_enabled,
        }

    @app.post("/api/sessions")
    async def create_session() -> dict[str, str]:
        session_id = await app.state.session_manager.create_session()
        return {"session_id": session_id}

    @app.get("/api/sessions")
    async def list_sessions() -> list[dict[str, str]]:
        return app.state.session_manager.list_sessions()

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, object]:
        try:
            session = app.state.session_manager.get_session(session_id)
        except SessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail="会话不存在") from exc
        return session

    @app.post("/api/sessions/reset")
    async def reset_session(request: SessionRequest) -> dict[str, str]:
        try:
            await app.state.session_manager.reset_session(request.session_id)
        except SessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail="会话不存在") from exc
        except SessionBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "ok"}

    @app.post("/api/sessions/{session_id}/images", status_code=201)
    async def upload_image(session_id: str, request: Request) -> dict[str, str]:
        manager: WebSessionManager = app.state.session_manager
        try:
            manager.require_session(session_id)
        except SessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail="会话不存在") from exc
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="单张图片最大 10 MB")
            data.extend(chunk)
        try:
            path = await asyncio.to_thread(manager.images.save, session_id, bytes(data))
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        return manager.images.describe(session_id, path)

    @app.get("/api/sessions/{session_id}/images/{image_id}")
    async def get_image(session_id: str, image_id: str, download: bool = False) -> FileResponse:
        manager: WebSessionManager = app.state.session_manager
        try:
            manager.require_session(session_id)
            path = manager.images.find(session_id, image_id)
        except (SessionNotFoundError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail="图片不存在") from exc
        return FileResponse(
            path,
            media_type=MEDIA_TYPES[path.suffix],
            filename=f"image-{path.name}" if download else None,
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @app.post("/api/chat")
    async def chat(request: MessageRequest) -> StreamingResponse:
        if not request.message.strip():
            raise HTTPException(status_code=400, detail="消息不能为空")

        manager: WebSessionManager = app.state.session_manager
        try:
            events = await manager.start_chat(
                request.session_id,
                request.message,
                request.image_ids,
                image_mode=request.image_mode,
            )
        except SessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail="会话不存在") from exc
        except SessionBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="参考图不在当前会话中") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        async def event_stream() -> AsyncIterator[str]:
            async with aclosing(events):
                async for event_type, payload in events:
                    yield f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()
