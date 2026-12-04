"""Reusable document ownership and access-scope authorization utilities."""

from __future__ import annotations

import enum
import hmac

from fastapi import HTTPException, status

from app.schemas.auth import AuthenticatedUser


class AccessScope(str, enum.Enum):
    """Supported visibility scopes for indexed academic resources."""

    PUBLIC = "public"
    PRIVATE = "private"


def is_resource_owner(user: AuthenticatedUser | None, owner_clerk_id: str | None) -> bool:
    """Compare verified Clerk subject against stored owner_clerk_id securely."""
    if user is None or not owner_clerk_id:
        return False
    return hmac.compare_digest(user.clerk_user_id, owner_clerk_id.strip())


def assert_resource_owner(
    user: AuthenticatedUser,
    owner_clerk_id: str | None,
    *,
    conceal_existence: bool = False,
) -> None:
    """Require that the verified caller owns the target resource."""
    if is_resource_owner(user, owner_clerk_id):
        return

    if conceal_existence:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found.",
        )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to access or modify this resource.",
    )


def authorize_resource_access(
    *,
    user: AuthenticatedUser | None,
    access_scope: str,
    is_approved: bool,
    owner_clerk_id: str | None,
    require_ownership: bool = False,
    conceal_private: bool = True,
) -> None:
    """Enforce separated public-approved vs private-owner access policies.

    - Ownership-only actions (edit, delete, re-index) require matching verified Clerk owner.
    - Public read access requires `access_scope == "public"` AND `is_approved == True`.
    - Private or unapproved resource reads are restricted strictly to the verified owner.
    """
    if require_ownership:
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing authentication credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        assert_resource_owner(
            user,
            owner_clerk_id,
            conceal_existence=conceal_private and access_scope == AccessScope.PRIVATE.value,
        )
        return

    if access_scope == AccessScope.PUBLIC.value and is_approved:
        return

    if user is None:
        if conceal_private:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Resource not found.",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to access this resource.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    assert_resource_owner(user, owner_clerk_id, conceal_existence=conceal_private)
