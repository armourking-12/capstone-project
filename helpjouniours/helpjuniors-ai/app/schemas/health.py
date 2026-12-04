"""Pydantic v2 response schemas for health checks and standard API errors."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = Field(description="Overall service liveness status ('ok')")
    app: str
    version: str
    environment: str
    timestamp: str
    quota_limits: dict[str, int]


class DatabaseHealthResponse(BaseModel):
    status: str = Field(description="'ok' when connected, 'unavailable' otherwise")
    configured: bool
    connected: bool
    dialect: str | None = None
    latency_ms: float | None = None
    error: str | None = None
    timestamp: str


class ErrorResponse(BaseModel):
    error: str
    detail: Any | None = None
    request_id: str | None = None
