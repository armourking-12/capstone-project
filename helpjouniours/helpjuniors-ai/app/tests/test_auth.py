"""Tests for Clerk JWT verification, JWKS caching/rotation, /api/v1/auth/me, and ownership authorization."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.api.dependencies.auth import get_jwt_verifier
from app.core.authorization import AccessScope, assert_resource_owner, authorize_resource_access
from app.core.config import Settings
from app.core.security import ClerkJWTVerifier, JWKSCache
from app.main import create_app
from app.schemas.auth import AuthenticatedUser

ISSUER_URL = "https://clerk.example.test"
JWKS_URL = "https://clerk.example.test/.well-known/jwks.json"


def _generate_rsa_keypair(kid: str) -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    return private_key, public_jwk


def _sign_token(
    private_key: Any,
    kid: str,
    *,
    sub: str = "user_test_123",
    iss: str = ISSUER_URL,
    aud: str | None = None,
    azp: str | None = "http://localhost:3000",
    exp_offset: int = 300,
    iat_offset: int = -5,
    alg: str = "RS256",
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": sub,
        "iss": iss,
        "iat": now + iat_offset,
        "exp": now + exp_offset,
    }
    if aud is not None:
        payload["aud"] = aud
    if azp is not None:
        payload["azp"] = azp
    return jwt.encode(payload, private_key, algorithm=alg, headers={"kid": kid})


def _make_auth_client(
    settings: Settings,
    transport: httpx.MockTransport,
    *,
    refresh_cooldown_seconds: float = 0.0,
) -> tuple[AsyncClient, JWKSCache]:
    app = create_app(settings_override=settings)
    mock_http = httpx.AsyncClient(transport=transport)
    cache = JWKSCache(
        settings.clerk_jwks_url,
        ttl_seconds=settings.clerk_jwks_cache_ttl_seconds,
        timeout_seconds=settings.clerk_jwks_timeout_seconds,
        refresh_cooldown_seconds=refresh_cooldown_seconds,
        http_client=mock_http,
    )
    verifier = ClerkJWTVerifier(settings, jwks_cache=cache)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, cache


def _auth_settings(
    *,
    audience: str = "",
    authorized_parties: str = "http://localhost:3000,https://helpjuniours.store",
    auth_enabled: bool = True,
) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        environment="test",
        clerk_auth_enabled=auth_enabled,
        clerk_issuer_url=ISSUER_URL,
        clerk_jwks_url=JWKS_URL,
        clerk_auth_audience=audience,
        clerk_authorized_parties=authorized_parties,
    )


async def test_auth_me_missing_authorization_header():
    _, jwk1 = _generate_rsa_keypair("kid-1")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        res = await client.get("/api/v1/auth/me")

    assert res.status_code == 401
    assert res.headers.get("www-authenticate") == "Bearer"


async def test_auth_me_rejects_incorrect_bearer_scheme():
    _, jwk1 = _generate_rsa_keypair("kid-1")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        for bad_header in ("Basic dXNlcjpwYXNz", "Token abc.def.ghi", "Bearer", "Bearer a b"):
            res = await client.get("/api/v1/auth/me", headers={"Authorization": bad_header})
            assert res.status_code == 401


async def test_auth_me_rejects_malformed_jwt():
    _, jwk1 = _generate_rsa_keypair("kid-1")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        for bad_jwt in ("not-a-jwt", "only.two", "a.b.c"):
            res = await client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_jwt}"}
            )
            assert res.status_code == 401


async def test_auth_me_rejects_invalid_signature():
    _, jwk1 = _generate_rsa_keypair("kid-1")
    wrong_private, _ = _generate_rsa_keypair("kid-1")
    token = _sign_token(wrong_private, "kid-1")

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 401


async def test_auth_me_rejects_expired_token():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    expired_token = _sign_token(priv1, "kid-1", exp_offset=-120, iat_offset=-300)

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        res = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_token}"}
        )

    assert res.status_code == 401


async def test_auth_me_rejects_invalid_issuer():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    token = _sign_token(priv1, "kid-1", iss="https://evil-issuer.example")

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 401


async def test_auth_me_audience_validation_when_configured():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    wrong_aud_token = _sign_token(priv1, "kid-1", aud="wrong-service")
    good_aud_token = _sign_token(priv1, "kid-1", aud="helpjuniors-api")

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(audience="helpjuniors-api"), transport)

    async with client:
        bad_res = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_aud_token}"}
        )
        assert bad_res.status_code == 401

        good_res = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {good_aud_token}"}
        )
        assert good_res.status_code == 200
        assert good_res.json()["user"]["clerk_user_id"] == "user_test_123"


async def test_auth_me_rejects_algorithm_confusion_and_bad_azp():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    hs_token = jwt.encode(
        {"sub": "user_1", "iss": ISSUER_URL, "iat": int(time.time()), "exp": int(time.time()) + 60},
        "hmac-secret-for-algorithm-confusion-test-32bytes",
        algorithm="HS256",
        headers={"kid": "kid-1"},
    )
    bad_azp_token = _sign_token(priv1, "kid-1", azp="https://untrusted-site.evil")

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"keys": [jwk1]}))
    client, _ = _make_auth_client(_auth_settings(), transport)

    async with client:
        res_hs = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {hs_token}"})
        assert res_hs.status_code == 401

        res_azp = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_azp_token}"}
        )
        assert res_azp.status_code == 401


async def test_auth_me_valid_token_and_in_memory_jwks_caching():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    token = _sign_token(priv1, "kid-1", sub="user_2abcXYZ")

    fetch_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, json={"keys": [jwk1]})

    client, _ = _make_auth_client(_auth_settings(), httpx.MockTransport(handler))

    async with client:
        res1 = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        res2 = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert res1.status_code == 200
    assert res2.status_code == 200
    assert res1.json() == {"authenticated": True, "user": {"clerk_user_id": "user_2abcXYZ"}}
    assert token not in res1.text
    assert fetch_count == 1  # JWKS was cached in memory across requests


async def test_auth_me_unknown_kid_and_key_rotation_refresh():
    priv1, jwk1 = _generate_rsa_keypair("kid-1")
    priv2, jwk2 = _generate_rsa_keypair("kid-2")
    token_kid1 = _sign_token(priv1, "kid-1", sub="user_old")
    token_kid2 = _sign_token(priv2, "kid-2", sub="user_rotated")
    token_unknown = _sign_token(priv2, "kid-nonexistent", sub="user_bad")

    phase = 1
    fetch_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        if phase == 1:
            return httpx.Response(200, json={"keys": [jwk1]})
        return httpx.Response(200, json={"keys": [jwk1, jwk2]})

    client, _ = _make_auth_client(
        _auth_settings(),
        httpx.MockTransport(handler),
        refresh_cooldown_seconds=0.0,
    )

    async with client:
        # 1. Warm cache with kid-1
        res1 = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token_kid1}"}
        )
        assert res1.status_code == 200
        assert fetch_count == 1

        # 2. Rotate keys on Clerk side -> kid-2 triggers refresh and succeeds
        phase = 2
        res2 = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token_kid2}"}
        )
        assert res2.status_code == 200
        assert res2.json()["user"]["clerk_user_id"] == "user_rotated"
        assert fetch_count == 2

        # 3. Unknown kid still absent after refresh -> 401
        res_unknown = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token_unknown}"}
        )
        assert res_unknown.status_code == 401


async def test_auth_me_returns_503_when_jwks_unavailable():
    priv1, _ = _generate_rsa_keypair("kid-1")
    token = _sign_token(priv1, "kid-1")

    def failing_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network unreachable")

    client, _ = _make_auth_client(_auth_settings(), httpx.MockTransport(failing_handler))

    async with client:
        res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 503
    assert "ConnectError" not in res.text
    assert JWKS_URL not in res.text


def test_production_settings_disallow_disabling_or_omitting_clerk_auth():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            environment="production",
            clerk_auth_enabled=False,
            clerk_issuer_url=ISSUER_URL,
            clerk_jwks_url=JWKS_URL,
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            environment="production",
            clerk_auth_enabled=True,
            clerk_issuer_url="",
            clerk_jwks_url="",
        )


def test_ownership_authorization_match_and_mismatch():
    owner = AuthenticatedUser(
        clerk_user_id="user_owner_1",
        issuer=ISSUER_URL,
        issued_at=100,
        expires_at=9999999999,
    )
    other_user = AuthenticatedUser(
        clerk_user_id="user_other_2",
        issuer=ISSUER_URL,
        issued_at=100,
        expires_at=9999999999,
    )

    # Owner match passes
    assert_resource_owner(owner, "user_owner_1")
    authorize_resource_access(
        user=owner,
        access_scope=AccessScope.PRIVATE.value,
        is_approved=False,
        owner_clerk_id="user_owner_1",
        require_ownership=True,
    )

    # Ownership mismatch raises 403 (or 404 when concealing private resource)
    with pytest.raises(HTTPException) as exc_403:
        assert_resource_owner(other_user, "user_owner_1")
    assert exc_403.value.status_code == 403

    with pytest.raises(HTTPException) as exc_404:
        authorize_resource_access(
            user=other_user,
            access_scope=AccessScope.PRIVATE.value,
            is_approved=False,
            owner_clerk_id="user_owner_1",
            conceal_private=True,
        )
    assert exc_404.value.status_code == 404

    # Public approved document is readable even without authentication,
    # unless ownership is explicitly required (e.g. delete/edit).
    authorize_resource_access(
        user=None,
        access_scope=AccessScope.PUBLIC.value,
        is_approved=True,
        owner_clerk_id="user_owner_1",
        require_ownership=False,
    )

    with pytest.raises(HTTPException) as exc_unauth_write:
        authorize_resource_access(
            user=None,
            access_scope=AccessScope.PUBLIC.value,
            is_approved=True,
            owner_clerk_id="user_owner_1",
            require_ownership=True,
        )
    assert exc_unauth_write.value.status_code == 401
