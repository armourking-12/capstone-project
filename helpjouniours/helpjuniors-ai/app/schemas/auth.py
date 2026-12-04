"""Pydantic v2 schemas for Clerk authentication responses and verified user context."""

from __future__ import annotations

from pydantic import BaseModel, Field


class AuthenticatedUser(BaseModel):
    """Verified caller identity extracted strictly from a Clerk-signed JWT."""

    clerk_user_id: str = Field(min_length=1)
    issuer: str = Field(min_length=1)
    issued_at: int
    expires_at: int


class AuthUserPublic(BaseModel):
    """Minimal safe user representation returned by /api/v1/auth/me."""

    clerk_user_id: str


class AuthMeResponse(BaseModel):
    """Response schema for GET /api/v1/auth/me."""

    authenticated: bool = True
    user: AuthUserPublic
