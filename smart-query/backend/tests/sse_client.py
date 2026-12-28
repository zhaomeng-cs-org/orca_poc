"""Incremental ASGI transport for testing the real SSE response path.

httpx's stock ASGITransport buffers the whole response. This transport keeps
the ASGI ``send`` messages in a queue, so tests can break mid-stream and the
test client can deliver ``http.disconnect`` exactly like a network client.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
from starlette.types import ASGIApp, Message, Scope


class _Stream(httpx.AsyncByteStream):
    def __init__(
        self,
        queue: asyncio.Queue[bytes | None],
        state: dict[str, Any],
        disconnect: asyncio.Event,
        task: asyncio.Task[None],
    ) -> None:
        self.queue = queue
        self.state = state
        self.disconnect = disconnect
        self.task = task

    async def __aiter__(self) -> Any:
        while True:
            item = await self.queue.get()
            if item is None:
                error = self.state.get("error")
                if error is not None:
                    raise error
                return
            yield item

    async def aclose(self) -> None:
        # Prefer the regular ASGI disconnect path so the app can clean up.
        self.disconnect.set()
        try:
            await asyncio.wait_for(asyncio.shield(self.task), timeout=5)
        except TimeoutError:
            self.task.cancel()
        except asyncio.CancelledError:
            self.task.cancel()
            raise
        finally:
            if not self.task.done():
                self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await self.task


class StreamingASGITransport(httpx.AsyncBaseTransport):
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(key.lower(), value) for key, value in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": ("test-client", 12345),
            "root_path": "",
        }
        body_iterator = cast(AsyncIterator[bytes], request.stream).__aiter__()
        request_complete = False
        disconnect = asyncio.Event()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        state: dict[str, Any] = {"status": None, "headers": [], "error": None}
        started = asyncio.Event()

        async def receive() -> Message:
            nonlocal request_complete
            if request_complete:
                await disconnect.wait()
                return {"type": "http.disconnect"}
            try:
                chunk = await body_iterator.__anext__()
            except StopAsyncIteration:
                request_complete = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.request", "body": chunk, "more_body": True}

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["headers"] = message.get("headers", [])
                started.set()
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    await queue.put(bytes(body))
                if not message.get("more_body", False):
                    await queue.put(None)

        async def runner() -> None:
            try:
                await self.app(scope, receive, send)
            except BaseException as exc:  # reported through the response stream
                state["error"] = exc
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        start_task = asyncio.create_task(started.wait())
        await asyncio.wait({task, start_task}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
        start_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await start_task
        if not started.is_set():
            if task.done() and state["error"] is not None:
                raise state["error"]
            raise RuntimeError("ASGI app finished without starting a response")
        status = int(state["status"])
        headers = [(key.decode(), value.decode()) for key, value in state["headers"]]
        return httpx.Response(
            status_code=status,
            headers=headers,
            stream=_Stream(queue, state, disconnect, task),
        )


__all__ = ["StreamingASGITransport"]
