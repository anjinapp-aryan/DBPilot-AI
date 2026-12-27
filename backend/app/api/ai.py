import asyncio
import hashlib
import hmac
import json
import secrets
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import aclosing, suppress
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send

from app.ai.chat_message import ChatMessage
from app.ai.exceptions import AIBusyError, AIQuotaExhaustedError
from app.ai.prompts import SYSTEM_PROMPTS, ChatMode
from app.ai.service import AIGatewayService
from app.core.config import Settings
from app.core.dependencies import (
    get_abuse_guard,
    get_config,
    get_llm_gateway,
    get_usage_store,
)
from app.core.exceptions import AIProviderException, RateLimitException
from app.core.logging import get_logger
from app.core.quota import AbuseGuard
from app.core.usage import UsageStore, UsageStoreError
from app.middleware.rate_limit import client_ip
from app.models.api_response import ApiResponse

log = get_logger(__name__)

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])

Gateway = Annotated[AIGatewayService, Depends(get_llm_gateway)]
Config = Annotated[Settings, Depends(get_config)]
Guard = Annotated[AbuseGuard, Depends(get_abuse_guard)]
Usage = Annotated[UsageStore, Depends(get_usage_store)]
SessionId = Annotated[str | None, Header(alias="X-Session-ID", max_length=64)]

MAX_MESSAGE_CHARS = 8_000
_STREAM_ERROR = "The AI service could not complete the response. Please try again."


class ChatRequest(BaseModel):
    # Unknown fields (including a client "system" prompt) are ignored.
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    mode: ChatMode = "chat"


class ChatData(BaseModel):
    # Deliberately no provider: which model answered is not public.
    response: str


def _require_admin(
    config: Config, token: Annotated[str | None, Header(alias="X-Admin-Token")] = None
) -> None:
    """Open in development; elsewhere requires ADMIN_TOKEN (404 so it is not advertised)."""
    if config.backend_env == "development" and not config.admin_token:
        return
    if not config.admin_token or not secrets.compare_digest(
        (token or "").encode(), config.admin_token.encode()
    ):
        raise HTTPException(status_code=404, detail="Not Found")


def _ensure_enabled(config: Settings) -> None:
    if not config.ai_enabled:
        raise AIProviderException("AI features are temporarily disabled.")


_DAILY_REJECTIONS = {
    "requests": ("daily_budget", "The demo's daily AI budget is used up."),
    "ip": ("ip_day", "You reached today's request limit."),
    "session": ("session_day", "This session reached today's request limit."),
}


def _subject(config: Settings, kind: str, value: str) -> str:
    """Counter key that does not store the address or session ID itself."""
    digest = hmac.new(config.secret_key.encode(), value.encode(), hashlib.sha256)
    return f"{kind}:{digest.hexdigest()[:32]}"


async def _take_daily(
    usage: UsageStore, config: Settings, address: str, session_id: str | None
) -> None:
    """Count one request against the daily budgets: all of them, or none."""
    counters = [(_subject(config, "ip", address), config.ai_ip_requests_per_day)]
    if session_id:
        counters.append(
            (_subject(config, "session", session_id), config.ai_session_requests_per_day)
        )
    # The shared row goes last so that it is locked for the shortest time.
    counters.append(("requests", config.ai_daily_request_budget))
    try:
        exhausted = await usage.take_all(counters)
    except UsageStoreError as exc:
        raise AIProviderException("The demo cannot verify its daily AI budget.") from exc
    if exhausted is not None:
        scope, message = _DAILY_REJECTIONS[exhausted.split(":")[0]]
        raise RateLimitException(message, details=[{"scope": scope}])


T = TypeVar("T")


async def _wait_for_disconnect(request: Request) -> None:
    # Request.is_disconnected() never sees the message behind BaseHTTPMiddleware,
    # so wait on the channel itself. The body has already been consumed.
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def _cancel_on_disconnect(request: Request, work: Coroutine[Any, Any, T]) -> T:
    """Run ``work``, abandoning it when the client goes away.

    Starlette does this for streaming responses but not for ordinary handlers.
    """
    task = asyncio.create_task(work)
    watcher = asyncio.create_task(_wait_for_disconnect(request))
    try:
        done, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return task.result()
        log.info("ai_chat_client_disconnected")
        raise HTTPException(status_code=499, detail="Client closed request")
    finally:
        for pending in (task, watcher):
            pending.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(task, watcher, return_exceptions=True)


class _BoundedStream(StreamingResponse):
    """A stream with a total deadline that always closes what it holds."""

    def __init__(
        self,
        source: AsyncGenerator[str, None],
        deadline_seconds: float,
        on_close: Callable[[], None],
    ) -> None:
        super().__init__(source, media_type="text/event-stream")
        self._source = source
        self._deadline = deadline_seconds
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with asyncio.timeout(self._deadline):
                await super().__call__(scope, receive, send)
        except TimeoutError:
            log.warning("ai_chat_stream_deadline_exceeded")
            raise  # the connection is closed, so a cut-off answer is not mistaken for whole
        finally:
            # A disconnect or deadline can leave the generator suspended at
            # ``yield``; close it now rather than at garbage collection.
            try:
                await self._source.aclose()
            finally:
                self._on_close()


@router.get("/health", response_model=ApiResponse[dict[str, str]])
def ai_health(gateway: Gateway) -> ApiResponse[dict[str, str]]:
    """Public: only whether AI can be used. Provider detail needs the admin token."""
    return ApiResponse(data={"status": "UP" if gateway.available() else "DOWN"})


@router.get(
    "/providers",
    response_model=ApiResponse[list[dict[str, Any]]],
    dependencies=[Depends(_require_admin)],
)
def ai_providers(gateway: Gateway) -> ApiResponse[list[dict[str, Any]]]:
    return ApiResponse(data=gateway.provider_statuses())


@router.get(
    "/stats",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(_require_admin)],
)
def ai_stats(gateway: Gateway) -> ApiResponse[dict[str, Any]]:
    return ApiResponse(data=gateway.stats())


@router.post("/chat", response_model=ApiResponse[ChatData])
async def ai_chat(
    payload: ChatRequest,
    request: Request,
    gateway: Gateway,
    config: Config,
    guard: Guard,
    usage: Usage,
    session_id: SessionId = None,
) -> ApiResponse[ChatData]:
    """Anonymous chat over the AI gateway, bounded by AbuseGuard.

    AIGatewayError is intentionally not caught here — the global handler in
    app/middleware/exceptions.py renders it as a standard error envelope.
    """
    _ensure_enabled(config)
    address = client_ip(request)
    guard.acquire(address)
    try:
        await _take_daily(usage, config, address, session_id)
        response = await _cancel_on_disconnect(
            request,
            gateway.chat([ChatMessage.user(payload.message)], system=SYSTEM_PROMPTS[payload.mode]),
        )
    finally:
        guard.release(address)
    return ApiResponse(data=ChatData(response=response))


@router.post("/chat/stream")
async def ai_chat_stream(
    payload: ChatRequest,
    request: Request,
    gateway: Gateway,
    config: Config,
    guard: Guard,
    usage: Usage,
    session_id: SessionId = None,
) -> StreamingResponse:
    """SSE variant of /chat.

    Errors raised mid-stream happen after headers are sent, so they are emitted
    as an `event: error` frame with a fixed message; details only go to logs.
    """
    _ensure_enabled(config)
    address = client_ip(request)
    guard.acquire(address)
    try:
        await _take_daily(usage, config, address, session_id)
    except BaseException:
        guard.release(address)
        raise

    async def event_source() -> AsyncGenerator[str, None]:
        messages = [ChatMessage.user(payload.message)]
        try:
            async with aclosing(
                gateway.stream_chat(messages, system=SYSTEM_PROMPTS[payload.mode])
            ) as tokens:
                async for token in tokens:
                    yield f"data: {json.dumps({'token': token})}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:  # noqa: BLE001 - stream-safe error framing, not a swallow
            log.warning("ai_chat_stream_failed", error_type=type(exc).__name__, error=str(exc))
            public = isinstance(exc, AIQuotaExhaustedError | AIBusyError)
            message = str(exc) if public else _STREAM_ERROR
            yield f"event: error\ndata: {json.dumps({'message': message})}\n\n"

    return _BoundedStream(
        event_source(),
        # The gateway bounds waiting on providers; this also covers slow readers.
        deadline_seconds=config.ai_request_deadline_seconds + config.http_write_timeout_seconds,
        on_close=lambda: guard.release(address),
    )
