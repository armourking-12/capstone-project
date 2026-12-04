"""FastAPI application factory, lifespan hooks, and security middleware."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes.auth import router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.extraction import router as extraction_router
from app.api.routes.health import router as health_router
from app.api.routes.intelligence import router as intelligence_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.database.connection import db_manager, init_database
from app.schemas.health import ErrorResponse

logger = get_logger(__name__)


def create_app(settings_override: Settings | None = None) -> FastAPI:
    """Create and configure the HelpJuniors GraphRAG FastAPI application."""
    settings = settings_override or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(level=settings.log_level, log_format=settings.log_format)
        init_database(settings)
        logger.info(
            "Starting HelpJuniors GraphRAG service",
            extra={
                "extra_fields": {
                    "environment": settings.environment,
                    "version": settings.app_version,
                }
            },
        )
        try:
            yield
        finally:
            await db_manager.dispose()
            logger.info("HelpJuniors GraphRAG service stopped")

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        lifespan=lifespan,
    )

    if settings_override is not None:
        application.dependency_overrides[get_settings] = lambda: settings_override

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Internal-Token"],
    )

    @application.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_ctx.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Process-Time-Ms"] = str(elapsed_ms)
            logger.info(
                "HTTP request completed",
                extra={
                    "extra_fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "latency_ms": elapsed_ms,
                    }
                },
            )
            return response
        finally:
            request_id_ctx.reset(token)

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        req_id = request_id_ctx.get()
        if isinstance(exc.detail, dict):
            payload = ErrorResponse(
                error=str(exc.detail.get("error_code") or exc.detail.get("message") or "Request Error"),
                detail=exc.detail,
                request_id=req_id,
            )
        else:
            payload = ErrorResponse(
                error=str(exc.detail),
                request_id=req_id,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content=payload.model_dump(),
            headers=exc.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = request_id_ctx.get()
        payload = ErrorResponse(
            error="Validation Error",
            detail=exc.errors(),
            request_id=req_id,
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=payload.model_dump(),
        )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        req_id = request_id_ctx.get()
        logger.error(
            "Unhandled exception during HTTP request",
            exc_info=exc,
            extra={"extra_fields": {"error_type": type(exc).__name__}},
        )
        payload = ErrorResponse(
            error="Internal Server Error",
            request_id=req_id,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=payload.model_dump(),
        )

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(extraction_router)
    application.include_router(intelligence_router)
    application.include_router(chat_router)
    return application


app = create_app()
