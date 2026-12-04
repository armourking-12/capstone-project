"""Reusable FastAPI authentication dependencies."""

from __future__ import annotations

from functools import lru_cache

from fastapi import Depends, HTTPException, Request, status

from app.core.config import Settings, get_settings
from app.core.security import (
    AuthenticationError,
    AuthServiceUnavailableError,
    ClerkJWTVerifier,
)
from app.schemas.auth import AuthenticatedUser


def extract_bearer_token(authorization_header: str | None) -> str:
    """Extract JWT from `Authorization: Bearer <token>` header."""
    if not authorization_header:
        raise AuthenticationError("Missing authentication credentials.")

    parts = authorization_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthenticationError("Invalid authentication scheme.")

    return parts[1]


@lru_cache(maxsize=4)
def _cached_verifier(
    issuer_url: str,
    jwks_url: str,
    audience: str,
    authorized_parties: str,
    allowed_algorithms: str,
    ttl_seconds: int,
    timeout_seconds: float,
    leeway_seconds: int,
    auth_enabled: bool,
) -> ClerkJWTVerifier:
    """Keep one in-memory JWKS cache per active auth configuration."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        clerk_auth_enabled=auth_enabled,
        clerk_issuer_url=issuer_url,
        clerk_jwks_url=jwks_url,
        clerk_auth_audience=audience,
        clerk_authorized_parties=authorized_parties,
        clerk_allowed_algorithms=allowed_algorithms,
        clerk_jwks_cache_ttl_seconds=ttl_seconds,
        clerk_jwks_timeout_seconds=timeout_seconds,
        clerk_jwt_leeway_seconds=leeway_seconds,
    )
    return ClerkJWTVerifier(settings)


def get_jwt_verifier(settings: Settings = Depends(get_settings)) -> ClerkJWTVerifier:
    """Provide cached ClerkJWTVerifier instance for the active settings."""
    return _cached_verifier(
        settings.clerk_issuer_url,
        settings.clerk_jwks_url,
        settings.clerk_auth_audience,
        settings.clerk_authorized_parties,
        settings.clerk_allowed_algorithms,
        settings.clerk_jwks_cache_ttl_seconds,
        settings.clerk_jwks_timeout_seconds,
        settings.clerk_jwt_leeway_seconds,
        settings.clerk_auth_enabled,
    )


async def get_current_user(
    request: Request,
    verifier: ClerkJWTVerifier = Depends(get_jwt_verifier),
) -> AuthenticatedUser:
    """Require and cryptographically verify a Clerk Bearer session token."""
    try:
        token = extract_bearer_token(request.headers.get("Authorization"))
        return await verifier.verify_token(token)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AuthServiceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


async def get_optional_current_user(
    request: Request,
    verifier: ClerkJWTVerifier = Depends(get_jwt_verifier),
) -> AuthenticatedUser | None:
    """Verify Clerk Bearer token if provided; allow anonymous callers when omitted."""
    auth_header = request.headers.get("Authorization")
    if auth_header is None:
        return None
    return await get_current_user(request=request, verifier=verifier)
