"""Authentication endpoints (single-user password login & token check)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from .deps import AppContainer, get_container, require_auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str


@router.post("/login")
async def login(body: LoginRequest, container: AppContainer = Depends(get_container)) -> dict[str, object]:
    if not container.auth.verify_password(body.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="密码错误",
        )
    token, exp = container.auth.issue_token()
    return {
        "token": token,
        "token_type": "bearer",
        "expires_at": datetime.fromtimestamp(exp, tz=timezone.utc).isoformat(),
    }


@router.get("/me")
async def me(
    payload: dict[str, object] = Depends(require_auth),
    container: AppContainer = Depends(get_container),
) -> dict[str, object]:
    return {
        "authenticated": True,
        "auth_enabled": container.auth.enabled,
        "subject": payload.get("sub", "admin"),
        "exp": payload.get("exp"),
    }
