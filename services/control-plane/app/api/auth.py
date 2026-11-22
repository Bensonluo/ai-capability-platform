"""Admin login: password exchange for a signed session token."""

import logging

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.services.auth import (
    auth_enforced,
    get_throttle,
    issue_token,
    verify_admin_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
log = logging.getLogger(__name__)


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    # username reserved for future multi-account support


class LoginOut(BaseModel):
    token: str
    expires_at: int  # unix seconds


@router.post("/login", response_model=LoginOut)
async def login(body: LoginIn) -> LoginOut:
    settings = get_settings()
    if not auth_enforced():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="admin auth not configured (set CAP_ADMIN_PASSWORD)",
        )
    throttle = get_throttle()
    try:
        throttle.check()
    except RuntimeError as e:
        retry_after = str(e).split(":")[1]
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"too many failed attempts; retry after {retry_after}s",
            headers={"Retry-After": retry_after},
        ) from None
    if not verify_admin_password(body.password):
        lockout = throttle.record_failure()
        if lockout:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"too many failed attempts; locked for {lockout}s",
            )
        log.warning("admin login failed (failures=%d)", throttle.failures)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid password")
    throttle.record_success()
    token = issue_token(settings.session_secret or "insecure-dev-secret")
    return LoginOut(token=token.raw, expires_at=token.expires_at)


@router.get("/me")
async def me() -> dict:
    """Session echo for the portal header."""
    return {"role": "admin", "username": "admin"}


@router.post("/logout")
async def logout() -> dict:
    # stateless token: revocation = rotate CAP_SESSION_SECRET
    return {"ok": True}
