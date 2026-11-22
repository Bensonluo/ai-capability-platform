"""Health / readiness probes."""

from fastapi import APIRouter
from sqlalchemy import text

from app.db import get_session

router = APIRouter(prefix="/api/v1/ops", tags=["ops"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz() -> dict[str, str]:
    session_gen = get_session()
    session = await session_gen.__anext__()
    try:
        await session.execute(text("SELECT 1"))
        return {"status": "ready", "database": "ok"}
    finally:
        await session_gen.aclose()
