"""DrainCancelMiddleware swallows HTTP CancelledError only while draining.

Uvicorn's timeout_graceful_shutdown cancels leftover SSE. Starlette
BaseHTTPMiddleware then raises CancelledError from body_stream; without this
wrapper uvicorn logs ERROR: Exception in ASGI application on every rolling
deploy. Aborting the stream is still the intended Slack handoff.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from src.middleware.drain_cancel_middleware import DrainCancelMiddleware
from src.shutdown import get_drain_coordinator


@pytest.fixture(autouse=True)
def _reset_drain_state() -> Iterator[None]:
    """Keep the process-wide coordinator from leaking between tests."""
    get_drain_coordinator().reset()
    yield
    get_drain_coordinator().reset()


def _http_scope(path: str = "/") -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }


async def _empty_receive() -> dict[str, object]:
    return {"type": "http.request", "body": b"", "more_body": False}


class _RequestThenHang:
    """First call is the empty body; later calls wait for disconnect.

    StreamingResponse keeps calling receive() after the body starts. Repeating
    ``http.request`` makes BaseHTTPMiddleware raise RuntimeError instead of
    hanging the way a real leftover SSE does.
    """

    def __init__(self) -> None:
        self._sent_body = False

    async def __call__(self) -> dict[str, object]:
        if not self._sent_body:
            self._sent_body = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}


async def _noop_send(message: dict[str, object]) -> None:
    del message


async def _hanging_app(scope: Scope, receive: Receive, send: Send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await asyncio.Event().wait()


async def _cancel_after_start(coro: object) -> None:
    task = asyncio.create_task(coro)  # type: ignore[arg-type]
    await asyncio.sleep(0.02)
    task.cancel()
    await task


@pytest.mark.asyncio
async def test_http_cancel_while_draining_does_not_raise() -> None:
    """SIGTERM drain: leftover HTTP cancel must not surface to uvicorn."""
    get_drain_coordinator().begin_from_signal()
    app = DrainCancelMiddleware(_hanging_app)

    await _cancel_after_start(app(_http_scope(), _empty_receive, _noop_send))


@pytest.mark.asyncio
async def test_http_cancel_when_not_draining_reraises() -> None:
    """Client disconnect / unexpected cancel still propagates."""
    app = DrainCancelMiddleware(_hanging_app)

    with pytest.raises(asyncio.CancelledError):
        await _cancel_after_start(app(_http_scope(), _empty_receive, _noop_send))


class _Passthrough(BaseHTTPMiddleware):
    """The production stack uses BaseHTTPMiddleware; cancel hits body_stream."""

    async def dispatch(self, request: Request, call_next) -> Response:
        return await call_next(request)


def _streaming_app() -> FastAPI:
    app = FastAPI()

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        async def gen() -> AsyncIterator[bytes]:
            yield b"data: ping\n\n"
            await asyncio.Event().wait()

        return StreamingResponse(gen(), media_type="text/event-stream")

    app.add_middleware(_Passthrough)
    app.add_middleware(DrainCancelMiddleware)
    return app


@pytest.mark.asyncio
async def test_streaming_cancel_during_drain_does_not_raise() -> None:
    """BaseHTTPMiddleware + hanging SSE must not raise once drain has begun."""
    get_drain_coordinator().begin_from_signal()
    app = _streaming_app()
    messages: list[dict[str, object]] = []

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    task = asyncio.create_task(app(_http_scope("/stream"), _RequestThenHang(), send))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if any(m.get("type") == "http.response.body" for m in messages):
            break
    else:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        pytest.fail("streaming response never started")

    task.cancel()
    await task
