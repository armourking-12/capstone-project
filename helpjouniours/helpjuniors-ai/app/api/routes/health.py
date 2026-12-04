"""Health and readiness endpoints."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response, status

from app.core.config import Settings, get_settings
from app.core.limits import CostAndQuotaLimits
from app.database.connection import db_manager
from app.schemas.health import DatabaseHealthResponse, HealthResponse

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", response_model=HealthResponse, summary="Liveness check")
async def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Return service liveness metadata and configured cost-control caps."""
    limits = CostAndQuotaLimits.from_settings(settings)
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(timezone.utc).isoformat(),
        quota_limits={
            "daily_gemini_requests": limits.gemini_daily_request_limit,
            "monthly_gemini_requests": limits.gemini_monthly_request_limit,
            "daily_gemini_tokens": limits.gemini_daily_token_limit,
            "max_pages_per_document": limits.max_pages_per_document,
        },
    )


@router.get(
    "/db",
    response_model=DatabaseHealthResponse,
    summary="Database connectivity check",
)
async def database_health_check(response: Response) -> DatabaseHealthResponse:
    """Ping PostgreSQL (`SELECT 1`) and report connection status and latency."""
    result = await db_manager.check_health()
    if not result.connected:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return DatabaseHealthResponse(
        status="ok" if result.connected else "unavailable",
        configured=result.configured,
        connected=result.connected,
        dialect=result.dialect,
        latency_ms=result.latency_ms,
        error=result.error,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


@router.get(
    "/ready",
    response_model=DatabaseHealthResponse,
    summary="Readiness check",
)
async def readiness_check(response: Response) -> DatabaseHealthResponse:
    """Readiness probe verifying core dependencies before serving traffic."""
    return await database_health_check(response)
