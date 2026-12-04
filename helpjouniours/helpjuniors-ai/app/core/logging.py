"""Structured JSON logging with request correlation IDs and secret redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # PostgreSQL / MongoDB credentials in connection URIs
    (re.compile(r"(postgresql(?:\+\w+)?://[^:\s]+:)([^@\s]+)(@)"), r"\1***REDACTED***\3"),
    (re.compile(r"(mongodb(?:\+srv)?://[^:\s]+:)([^@\s]+)(@)"), r"\1***REDACTED***\3"),
    # Bearer tokens, raw JWTs, and common API key prefixes
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"\beyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\b"), "***REDACTED_JWT***"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "***REDACTED_GEMINI_KEY***"),
    (re.compile(r"\bsk_(?:live|test)_[0-9A-Za-z]{16,}\b"), "***REDACTED_CLERK_KEY***"),
)


def redact_sensitive_text(message: str) -> str:
    """Mask connection passwords, bearer tokens, and known API key prefixes."""
    cleaned = message
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON for cloud and local aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        req_id = request_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload["context"] = {
                k: redact_sensitive_text(str(v)) if isinstance(v, str) else v
                for k, v in extra_fields.items()
            }

        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=True)


class TextLogFormatter(logging.Formatter):
    """Human-readable formatter for local terminal debugging."""

    def format(self, record: logging.LogRecord) -> str:
        req_id = request_id_ctx.get()
        prefix = f"[{req_id}] " if req_id else ""
        msg = redact_sensitive_text(record.getMessage())
        base = f"{record.levelname:<8} {record.name}: {prefix}{msg}"
        if record.exc_info:
            base += "\n" + redact_sensitive_text(self.formatException(record.exc_info))
        return base


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure root logging handler safely without duplicating handlers."""
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = logging.StreamHandler(sys.stdout)
    formatter: logging.Formatter = (
        JsonLogFormatter() if log_format == "json" else TextLogFormatter()
    )
    handler.setFormatter(formatter)

    root_logger.handlers.clear()
    root_logger.addHandler(handler)

    # Keep noisy third-party loggers reasonable
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Return a module logger."""
    return logging.getLogger(name)
