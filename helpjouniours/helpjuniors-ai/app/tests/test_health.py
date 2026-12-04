"""Tests for FastAPI liveness, readiness, DB failures, and structured error responses."""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from app.database.connection import DatabaseHealthResult, db_manager
from app.main import create_app


async def test_health_endpoint_returns_ok_and_request_headers(client_with_db: AsyncClient):
    res = await client_with_db.get("/health", headers={"X-Request-ID": "req-test-123"})
    assert res.status_code == 200
    assert res.headers["X-Request-ID"] == "req-test-123"
    assert "X-Process-Time-Ms" in res.headers

    data = res.json()
    assert data["status"] == "ok"
    assert data["environment"] == "test"
    assert data["quota_limits"]["daily_gemini_requests"] == 200


async def test_health_db_returns_200_when_connected(client_with_db: AsyncClient):
    res = await client_with_db.get("/health/db")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["configured"] is True
    assert data["connected"] is True
    assert data["dialect"] == "sqlite"
    assert isinstance(data["latency_ms"], float)


async def test_health_db_returns_503_when_unconfigured(make_test_settings):
    settings = make_test_settings(db_filename=None)
    app = create_app(settings_override=settings)
    db_manager.configure(settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        res = await client.get("/health/db")

    assert res.status_code == 503
    data = res.json()
    assert data["status"] == "unavailable"
    assert data["configured"] is False
    assert data["connected"] is False


async def test_health_ready_returns_503_when_database_unavailable(
    client_with_db: AsyncClient, monkeypatch
):
    async def fake_check_health() -> DatabaseHealthResult:
        return DatabaseHealthResult(
            configured=True,
            connected=False,
            latency_ms=5.0,
            dialect="postgresql",
            error="OperationalError",
        )

    monkeypatch.setattr(db_manager, "check_health", fake_check_health)

    res = await client_with_db.get("/health/ready")
    assert res.status_code == 503
    data = res.json()
    assert data["status"] == "unavailable"
    assert data["connected"] is False
    assert data["error"] == "OperationalError"


async def test_unknown_route_returns_structured_404_with_request_id(client_with_db: AsyncClient):
    res = await client_with_db.get("/does-not-exist", headers={"X-Request-ID": "req-404-check"})
    assert res.status_code == 404
    data = res.json()
    assert data["error"] == "Not Found"
    assert data["request_id"] == "req-404-check"
