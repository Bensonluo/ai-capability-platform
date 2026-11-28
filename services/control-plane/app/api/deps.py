"""Shared FastAPI dependencies: DB session, gateway provider, service-token auth."""

from collections.abc import AsyncIterator

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.gateway.providers.apisix_crd import build_provider
from app.gateway.providers.base import GatewayProvider
from app.services.auth import auth_enforced, verify_token

# Module-level singleton; tests override via set_gateway_provider.
_provider: GatewayProvider | None = None


def set_gateway_provider(provider: GatewayProvider) -> None:
    global _provider
    _provider = provider


def get_gateway_provider() -> GatewayProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        _provider = build_provider(settings)
    return _provider


async def get_db() -> AsyncIterator[AsyncSession]:
    async for session in get_session():
        yield session


# L3 daily-quota counter; module-level singleton, injectable in tests.
from app.usage.quota import DayCounter, MonthCounter, build_counter, build_month_counter

_day_counter: DayCounter | None = None


def set_day_counter(counter: DayCounter) -> None:
    global _day_counter
    _day_counter = counter


def get_day_counter() -> DayCounter:
    global _day_counter
    if _day_counter is None:
        _day_counter = build_counter(get_settings().redis_url)
    return _day_counter


# L4 monthly budget counter (real-time ingest aggregation + task-submit gate)
_month_counter: MonthCounter | None = None


def set_month_counter(counter: MonthCounter) -> None:
    global _month_counter
    _month_counter = counter


def get_month_counter() -> MonthCounter:
    global _month_counter
    if _month_counter is None:
        _month_counter = build_month_counter(get_settings().redis_url)
    return _month_counter


async def require_service_token(x_service_token: str | None = Header(default=None)) -> str:
    """Auth for capability-side usage reporting (K8s Secret distributed)."""
    tokens = get_settings().service_token_set
    if not tokens:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="usage reporting not configured",
        )
    if x_service_token not in tokens:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid service token"
        )
    return x_service_token


async def require_admin(
    authorization: str | None = Header(default=None),
) -> None:
    """Admin gate: signed session token for a single admin.

    Empty CAP_ADMIN_PASSWORD disables the gate (dev/test); Bearer tokens
    are HMAC-signed with no shared state across replicas.
    """
    if not auth_enforced():
        return
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="admin session required (login via POST /api/v1/auth/login)",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not verify_token(token, get_settings().session_secret or "insecure-dev-secret"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or expired session"
        )


DbSession = Depends(get_db)
Provider = Depends(get_gateway_provider)
