"""Reject oversized or stalled request bodies before they are parsed."""

import asyncio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.middleware.exceptions import _error_response


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int, timeout_seconds: float = 10.0) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.timeout = timeout_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        # Count the bytes actually received; Content-Length can be absent or wrong.
        buffered: list[Message] = []
        size = 0
        try:
            # One deadline for the whole body, so trickling bytes does not extend it.
            async with asyncio.timeout(self.timeout):
                while True:
                    message = await receive()
                    buffered.append(message)
                    size += len(message.get("body", b""))
                    if size > self.max_bytes or not (
                        message["type"] == "http.request" and message.get("more_body", False)
                    ):
                        break
        except TimeoutError:
            response = _error_response(408, "request_timeout", "Request body took too long")
            await response(scope, receive, send)
            return
        if size > self.max_bytes:
            response = _error_response(413, "payload_too_large", "Request body is too large")
            await response(scope, receive, send)
            return

        async def replay() -> Message:
            return buffered.pop(0) if buffered else await receive()

        await self.app(scope, replay, send)
