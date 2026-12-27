"""Health probes. All public, so they name no dependency, version or provider."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.dependencies import get_db_probe, get_readiness_probe
from app.core.exceptions import DatabaseException
from app.core.readiness import ReadinessProbe
from app.middleware.rate_limit import limiter
from app.models.api_response import ApiResponse

router = APIRouter(tags=["health"])

DbProbe = Annotated[Callable[[], Awaitable[bool]], Depends(get_db_probe)]
Readiness = Annotated[ReadinessProbe, Depends(get_readiness_probe)]


@router.get("/health", response_model=ApiResponse[dict[str, str]])
@limiter.exempt
def health_check() -> ApiResponse[dict[str, str]]:
    """Dependency-free check used by the Render and Docker health checks."""
    return ApiResponse(data={"status": "ok"})


@router.get("/health/live", response_model=ApiResponse[dict[str, str]])
@limiter.exempt
def liveness() -> ApiResponse[dict[str, str]]:
    """Is the process responsive. No dependency checks."""
    return ApiResponse(data={"status": "alive"})


@router.get("/health/ready", response_model=ApiResponse[dict[str, str]])
@limiter.exempt
async def readiness(probe: DbProbe, state: Readiness) -> ApiResponse[dict[str, str]]:
    """Can this instance serve requests: 200, or 503 when the database is down."""
    if not await state.check(probe):
        raise DatabaseException("Service is not ready")
    return ApiResponse(data={"status": "ready"})
