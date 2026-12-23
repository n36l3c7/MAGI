"""Reject oversized upload bodies before they are parsed or spooled to disk.

A pure ASGI middleware for the upload endpoints (a path, or a pattern for one): a declared
``Content-Length`` over the limit is answered 413 at once; otherwise the body is counted while it
streams, and the request is cut off (and answered 413) as soon as it passes the limit, so the
multipart parser never sees more than that."""

import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Room for the multipart boundaries and the small form fields next to the file.
MULTIPART_OVERHEAD = 64 * 1024


class UploadLimitMiddleware:
    def __init__(
        self, app: ASGIApp, *, path: str | re.Pattern[str], max_bytes: Callable[[], int]
    ) -> None:
        self.app = app
        self.path = re.compile(re.escape(path)) if isinstance(path, str) else path
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.path.fullmatch(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        limit = self.max_bytes() + MULTIPART_OVERHEAD
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = limit + 1
                if declared > limit:
                    await _too_large(send, self.max_bytes())
                    return

        received = 0
        exceeded = False
        started = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded:
                if not started:
                    started = True
                    await _too_large(send, self.max_bytes())
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            if not exceeded:
                raise
            if not started:
                started = True
                await _too_large(send, self.max_bytes())


async def _too_large(send: Send, max_bytes: int) -> None:
    body = json.dumps(
        {
            "detail": {
                "code": "file_too_large",
                "message": f"The file exceeds the {max_bytes // (1024 * 1024)} MB limit",
            }
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
