"""Cryptographic Clerk JWT verification and in-memory JWKS key caching."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import InvalidTokenError, PyJWK

from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.auth import AuthenticatedUser

logger = get_logger(__name__)


class AuthenticationError(Exception):
    """Raised when credentials are missing, malformed, expired, or invalid (HTTP 401)."""


class AuthServiceUnavailableError(Exception):
    """Raised when Clerk JWKS/config is unavailable (HTTP 503); never bypasses auth."""


@dataclass
class _JWKSCacheEntry:
    keys_by_kid: dict[str, PyJWK]
    fetched_at: float


class JWKSCache:
    """Thread/async-safe in-memory JWKS cache supporting key rotation and timeouts."""

    def __init__(
        self,
        jwks_url: str,
        *,
        ttl_seconds: int = 3600,
        timeout_seconds: float = 5.0,
        refresh_cooldown_seconds: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._jwks_url = jwks_url
        self._ttl_seconds = ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._refresh_cooldown_seconds = refresh_cooldown_seconds
        self._http_client = http_client

        self._entry: _JWKSCacheEntry | None = None
        self._last_forced_refresh_at: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def jwks_url(self) -> str:
        return self._jwks_url

    def clear(self) -> None:
        """Clear cached public keys."""
        self._entry = None
        self._last_forced_refresh_at = 0.0

    def _is_expired(self, now: float) -> bool:
        if self._entry is None:
            return True
        return (now - self._entry.fetched_at) >= self._ttl_seconds

    async def _fetch_jwks(self) -> dict[str, PyJWK]:
        """Download and parse JWKS keys with explicit connect/read timeouts."""
        timeout = httpx.Timeout(
            timeout=self._timeout_seconds,
            connect=min(self._timeout_seconds, 3.0),
        )
        try:
            if self._http_client is not None:
                response = await self._http_client.get(self._jwks_url, timeout=timeout)
            else:
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                    response = await client.get(self._jwks_url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.error(
                "Failed to fetch Clerk JWKS",
                extra={"extra_fields": {"error_type": type(exc).__name__}},
            )
            raise AuthServiceUnavailableError(
                "Authentication verification service is temporarily unavailable."
            ) from exc

        raw_keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(raw_keys, list) or not raw_keys:
            logger.error("Clerk JWKS response contained no valid keys")
            raise AuthServiceUnavailableError(
                "Authentication verification service returned invalid key metadata."
            )

        keys_by_kid: dict[str, PyJWK] = {}
        for key_dict in raw_keys:
            if not isinstance(key_dict, dict):
                continue
            kid = key_dict.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            try:
                keys_by_kid[kid] = PyJWK.from_dict(key_dict)
            except Exception as exc:
                logger.warning(
                    "Skipped unparseable JWK entry",
                    extra={"extra_fields": {"error_type": type(exc).__name__}},
                )

        if not keys_by_kid:
            raise AuthServiceUnavailableError(
                "Authentication verification service returned no usable signing keys."
            )
        return keys_by_kid

    async def get_signing_key(self, kid: str) -> PyJWK:
        """Return signing key for `kid`, refreshing on expiry or unknown-kid rotation."""
        now = time.monotonic()

        # Fast path: valid cache and known key ID
        if not self._is_expired(now) and self._entry is not None and kid in self._entry.keys_by_kid:
            return self._entry.keys_by_kid[kid]

        async with self._lock:
            now = time.monotonic()
            if self._is_expired(now):
                keys = await self._fetch_jwks()
                self._entry = _JWKSCacheEntry(keys_by_kid=keys, fetched_at=now)

            assert self._entry is not None
            if kid in self._entry.keys_by_kid:
                return self._entry.keys_by_kid[kid]

            # Unknown `kid`: refresh once if cooldown has elapsed (supports key rotation safely)
            if (now - self._last_forced_refresh_at) >= self._refresh_cooldown_seconds:
                self._last_forced_refresh_at = now
                keys = await self._fetch_jwks()
                self._entry = _JWKSCacheEntry(keys_by_kid=keys, fetched_at=time.monotonic())
                if kid in self._entry.keys_by_kid:
                    return self._entry.keys_by_kid[kid]

        raise AuthenticationError("Invalid or expired authentication credentials.")


class ClerkJWTVerifier:
    """Verifies Clerk session JWTs cryptographically using cached JWKS public keys."""

    def __init__(
        self,
        settings: Settings,
        *,
        jwks_cache: JWKSCache | None = None,
    ) -> None:
        self._settings = settings
        self._jwks_cache = jwks_cache or (
            JWKSCache(
                settings.clerk_jwks_url,
                ttl_seconds=settings.clerk_jwks_cache_ttl_seconds,
                timeout_seconds=settings.clerk_jwks_timeout_seconds,
            )
            if settings.clerk_jwks_url
            else None
        )

    @property
    def jwks_cache(self) -> JWKSCache | None:
        return self._jwks_cache

    def _ensure_configured(self) -> JWKSCache:
        if not self._settings.clerk_auth_enabled:
            raise AuthServiceUnavailableError(
                "Authentication is disabled in configuration; protected routes cannot bypass auth."
            )
        if not self._settings.is_clerk_configured or self._jwks_cache is None:
            raise AuthServiceUnavailableError(
                "Clerk authentication is not configured on the backend."
            )
        return self._jwks_cache

    async def verify_token(self, token: str) -> AuthenticatedUser:
        """Verify JWT structure, algorithm, signature, issuer, audience, and timestamps."""
        jwks_cache = self._ensure_configured()

        cleaned = token.strip()
        if not cleaned or cleaned.count(".") != 2:
            raise AuthenticationError("Invalid or expired authentication credentials.")

        try:
            header = jwt.get_unverified_header(cleaned)
        except InvalidTokenError as exc:
            raise AuthenticationError("Invalid or expired authentication credentials.") from exc

        alg = header.get("alg")
        allowed_algs = self._settings.clerk_allowed_algorithm_list
        if not isinstance(alg, str) or alg not in allowed_algs:
            raise AuthenticationError("Invalid or expired authentication credentials.")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise AuthenticationError("Invalid or expired authentication credentials.")

        signing_key = await jwks_cache.get_signing_key(kid)

        decode_kwargs: dict[str, Any] = {
            "key": signing_key.key,
            "algorithms": allowed_algs,
            "issuer": self._settings.clerk_issuer_url,
            "leeway": self._settings.clerk_jwt_leeway_seconds,
            "options": {
                "require": ["sub", "exp", "iat", "iss"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iat": True,
                "verify_nbf": True,
                "verify_iss": True,
                "verify_aud": bool(self._settings.clerk_auth_audience),
            },
        }
        if self._settings.clerk_auth_audience:
            decode_kwargs["audience"] = self._settings.clerk_auth_audience

        try:
            payload = jwt.decode(cleaned, **decode_kwargs)
        except InvalidTokenError as exc:
            logger.warning(
                "Clerk JWT verification rejected token",
                extra={"extra_fields": {"reason": type(exc).__name__}},
            )
            raise AuthenticationError("Invalid or expired authentication credentials.") from exc

        subject = payload.get("sub")
        issuer = payload.get("iss")
        issued_at = payload.get("iat")
        expires_at = payload.get("exp")

        if (
            not isinstance(subject, str)
            or not subject.strip()
            or not isinstance(issuer, str)
            or not isinstance(issued_at, (int, float))
            or not isinstance(expires_at, (int, float))
        ):
            raise AuthenticationError("Invalid or expired authentication credentials.")

        # Explicitly reject tokens issued unreasonably far in the future.
        now_ts = int(time.time())
        if int(issued_at) > now_ts + self._settings.clerk_jwt_leeway_seconds:
            raise AuthenticationError("Invalid or expired authentication credentials.")

        # Validate Clerk Authorized Party (azp) if present and allowlist is configured.
        allowed_azp = self._settings.clerk_authorized_party_list
        if allowed_azp and "azp" in payload:
            azp = payload.get("azp")
            if not isinstance(azp, str) or azp.rstrip("/") not in allowed_azp:
                logger.warning("Clerk JWT rejected due to unauthorized azp claim")
                raise AuthenticationError("Invalid or expired authentication credentials.")

        return AuthenticatedUser(
            clerk_user_id=subject.strip(),
            issuer=issuer,
            issued_at=int(issued_at),
            expires_at=int(expires_at),
        )
