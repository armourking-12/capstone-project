"""Authentication verification endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.dependencies.auth import get_current_user
from app.schemas.auth import AuthenticatedUser, AuthMeResponse, AuthUserPublic

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


@router.get(
    "/me",
    response_model=AuthMeResponse,
    summary="Verify Clerk session token and return authenticated user identity",
)
async def get_authenticated_me(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AuthMeResponse:
    """Return verified Clerk user ID without echoing raw tokens."""
    return AuthMeResponse(
        authenticated=True,
        user=AuthUserPublic(clerk_user_id=current_user.clerk_user_id),
    )
