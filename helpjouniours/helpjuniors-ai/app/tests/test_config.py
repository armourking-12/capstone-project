"""Tests for configuration, Neon URL normalization, validation errors, quota guards, and redaction."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import (
    Settings,
    normalize_async_database_url,
    normalize_sync_database_url,
)
from app.core.limits import CostAndQuotaLimits, evaluate_quota_budget
from app.core.logging import redact_sensitive_text


def test_normalize_neon_async_url_strips_sslmode_and_channel_binding():
    raw = "postgresql://user:secret@ep-demo-pooler.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    url, connect_args = normalize_async_database_url(raw, connect_timeout_seconds=12)

    assert url == "postgresql+asyncpg://user:secret@ep-demo-pooler.aws.neon.tech/neondb"
    assert connect_args["ssl"] == "require"
    assert connect_args["timeout"] == 12


def test_normalize_sync_database_url_converts_asyncpg_to_psycopg():
    raw = "postgresql+asyncpg://user:secret@localhost:5432/helpjuniors?sslmode=require"
    sync_url = normalize_sync_database_url(raw)
    assert sync_url == "postgresql+psycopg://user:secret@localhost:5432/helpjuniors?sslmode=require"


def test_settings_ignores_website_database_url(monkeypatch):
    """Ensure GraphRAG never reuses the website's DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://website:pass@host/appdb")
    monkeypatch.delenv("GRAPH_DATABASE_URL", raising=False)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.effective_database_url is None

    monkeypatch.setenv("GRAPH_DATABASE_URL", "postgresql://graph:pass@host/graphdb")
    settings_with_graph = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings_with_graph.effective_database_url == "postgresql://graph:pass@host/graphdb"


def test_invalid_configuration_produces_understandable_errors():
    with pytest.raises(ValidationError) as exc_scheme:
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            graph_database_url="mysql://user:SuperSecret@localhost/db",
        )
    msg_scheme = str(exc_scheme.value)
    assert "GRAPH_DATABASE_URL" in msg_scheme
    assert "unsupported scheme" in msg_scheme
    assert "SuperSecret" not in msg_scheme

    with pytest.raises(ValidationError) as exc_host:
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            graph_database_url="postgresql:///missing_host",
        )
    assert "missing a database hostname" in str(exc_host.value)

    with pytest.raises(ValidationError) as exc_log:
        Settings(_env_file=None, log_level="VERBOSE")  # type: ignore[call-arg]
    assert "LOG_LEVEL" in str(exc_log.value)

    with pytest.raises(ValidationError) as exc_fmt:
        Settings(_env_file=None, log_format="xml")  # type: ignore[call-arg]
    assert "LOG_FORMAT" in str(exc_fmt.value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, port=99999)  # type: ignore[call-arg]


def test_evaluate_quota_budget_enforces_daily_and_monthly_caps():
    limits = CostAndQuotaLimits(
        gemini_daily_request_limit=10,
        gemini_monthly_request_limit=100,
        gemini_daily_token_limit=5000,
        max_pages_per_document=50,
        max_file_size_bytes=25 * 1024 * 1024,
    )

    ok = evaluate_quota_budget(
        limits=limits, daily_requests=9, monthly_requests=50, daily_tokens=4000
    )
    assert ok.allowed is True

    daily_blocked = evaluate_quota_budget(
        limits=limits, daily_requests=10, monthly_requests=50, daily_tokens=4000
    )
    assert daily_blocked.allowed is False
    assert "Daily Gemini request cap" in (daily_blocked.reason or "")

    monthly_blocked = evaluate_quota_budget(
        limits=limits, daily_requests=1, monthly_requests=100, daily_tokens=100
    )
    assert monthly_blocked.allowed is False
    assert "Monthly Gemini request cap" in (monthly_blocked.reason or "")

    token_blocked = evaluate_quota_budget(
        limits=limits, daily_requests=1, monthly_requests=10, daily_tokens=5000
    )
    assert token_blocked.allowed is False
    assert "Daily Gemini token cap" in (token_blocked.reason or "")


def test_redact_sensitive_text_masks_credentials_and_api_keys():
    raw = (
        "Failed connecting to postgresql+asyncpg://admin:SuperSecretPass@db.neon.tech/neondb "
        "with header Bearer eyJhbGciOiJIUzI1NiJ9.abc "
        "and raw token eyJhbGciOiJSUzI1NiIsImtpZCI6ImtpZC0xIn0.eyJzdWIiOiJ1c2VyXzEifQ.sig123 "
        "and key AIzaSyD1234567890abcdefghij "
        "and sk_test_1234567890abcdef"
    )
    redacted = redact_sensitive_text(raw)

    assert "SuperSecretPass" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "eyJhbGciOiJSUzI1NiIsImtpZCI6ImtpZC0xIn0" not in redacted
    assert "AIzaSyD1234567890abcdefghij" not in redacted
    assert "sk_test_1234567890abcdef" not in redacted
    assert "***REDACTED***" in redacted
    assert "***REDACTED_JWT***" in redacted
