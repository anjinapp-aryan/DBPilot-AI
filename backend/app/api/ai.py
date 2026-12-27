import json
import secrets
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from app.ai.chat_message import ChatMessage
from app.ai.exceptions import AIQuotaExhaustedError
from app.ai.prompts import SYSTEM_PROMPTS, ChatMode
from app.ai.service import AIGatewayService
from app.core.config import Settings
from app.core.dependencies import get_abuse_guard, get_config, get_llm_gateway
from app.core.exceptions import AIProviderException
from app.core.logging import get_logger
from app.core.quota import AbuseGuard
from app.middleware.rate_limit import client_ip
from app.models.api_response import ApiResponse

log = get_logger(__name__)

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])

Gateway = Annotated[AIGatewayService, Depends(get_llm_gateway)]
Config = Annotated[Settings, Depends(get_config)]
Guard = Annotated[AbuseGuard, Depends(get_abuse_guard)]
SessionId = Annotated[str | None, Header(alias="X-Session-ID", max_length=64)]

MAX_MESSAGE_CHARS = 8_000
_STREAM_ERROR = "The AI service could not complete the response. Please try again."


class ChatRequest(BaseModel):
    # Unknown fields (including a client "system" prompt) are ignored.
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    mode: ChatMode = "chat"


class ChatData(BaseModel):
    response: str
    provider: str | None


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


@router.get("/health", response_model=ApiResponse[dict[str, str]])
def ai_health(gateway: Gateway) -> ApiResponse[dict[str, str]]:
    return ApiResponse(data=gateway.health())


@router.get("/providers", response_model=ApiResponse[list[dict[str, Any]]])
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
    session_id: SessionId = None,
) -> ApiResponse[ChatData]:
    """Anonymous chat over the AI gateway, bounded by AbuseGuard.

    AIGatewayError is intentionally not caught here — the global handler in
    app/middleware/exceptions.py renders it as a standard error envelope.
    """
    _ensure_enabled(config)
    guard.acquire(client_ip(request), session_id)
    try:
        response = await gateway.chat(
            [ChatMessage.user(payload.message)], system=SYSTEM_PROMPTS[payload.mode]
        )
    finally:
        guard.release()
    return ApiResponse(data=ChatData(response=response, provider=gateway.last_used_provider))


@router.post("/chat/stream")
async def ai_chat_stream(
    payload: ChatRequest,
    request: Request,
    gateway: Gateway,
    config: Config,
    guard: Guard,
    session_id: SessionId = None,
) -> StreamingResponse:
    """SSE variant of /chat.

    Errors raised mid-stream happen after headers are sent, so they are emitted
    as an `event: error` frame with a fixed message; details only go to logs.
    """
    _ensure_enabled(config)
    guard.acquire(client_ip(request), session_id)
    released = False

    def release() -> None:
        # Called from both the generator and the background task: whichever runs
        # first wins, so a client disconnect cannot leak a concurrency slot.
        nonlocal released
        if not released:
            released = True
            guard.release()

    async def event_source() -> AsyncIterator[str]:
        messages = [ChatMessage.user(payload.message)]
        try:
            async for token in gateway.stream_chat(messages, system=SYSTEM_PROMPTS[payload.mode]):
                yield f"data: {json.dumps({'token': token})}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:  # noqa: BLE001 - stream-safe error framing, not a swallow
            log.warning("ai_chat_stream_failed", error_type=type(exc).__name__, error=str(exc))
            message = str(exc) if isinstance(exc, AIQuotaExhaustedError) else _STREAM_ERROR
            yield f"event: error\ndata: {json.dumps({'message': message})}\n\n"
        finally:
            release()

    return StreamingResponse(
        event_source(), media_type="text/event-stream", background=BackgroundTask(release)
    )
