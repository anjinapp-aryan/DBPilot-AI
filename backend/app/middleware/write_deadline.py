"""Drop clients that stop accepting the response.

Outermost, so it bounds the real socket write. Without it a reader that stalls
keeps the request, and everything it holds, open indefinitely. Pure ASGI:
raising here cancels the whole request and makes the server close the socket.
"""

import asyncio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger

log = get_logger(__name__)


class WriteDeadlineMiddleware:
    def __init__(self, app: ASGIApp, timeout_seconds: float) -> None:
        self.app = app
        self.timeout = timeout_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def bounded_send(message: Message) -> None:
            try:
                async with asyncio.timeout(self.timeout):
                    await send(message)
            except TimeoutError:
                log.warning("http_write_deadline_exceeded", path=scope.get("path"))
                raise

        await self.app(scope, receive, bounded_send)
