"""Usage event ingestion (§3.3 metering loop).

The capability-side reporter pushes batches with at-least-once semantics;
`event_id` is the idempotency key — replays are dropped, not double-counted.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.providers.apisix_crd import dns_name
from app.models import ApiKey
from app.models.usage import UsageEvent

log = logging.getLogger(__name__)


class UsageEventIn(BaseModel):
    """Wire format of one event pushed by framework/reporter.py."""

    event_id: str = Field(min_length=8, max_length=64)
    ts: datetime
    tenant_id: int
    workspace_id: int
    key_id: int | None = None
    # X-Consumer-Name injected by the gateway ({namespace}_{dns_name(key_prefix)}).
    # The control plane resolves it to a key_id.
    consumer_name: str | None = Field(default=None, max_length=128)
    capability_id: int
    capability_version: str = ""
    dimension: str = Field(min_length=1, max_length=50)
    quantity: float = Field(gt=0)
    latency_ms: int = 0
    status_code: int = 200
    trace_id: str = ""


class UsageBatchIn(BaseModel):
    events: list[UsageEventIn] = Field(min_length=1, max_length=1000)


@dataclass(frozen=True, slots=True)
class IngestResult:
    accepted: int
    duplicated: int
    fresh: list = field(default_factory=list)  # deduped events actually inserted


async def _resolve_key_ids(session: AsyncSession, fresh: list[UsageEventIn]) -> None:
    """Resolve consumer_name -> key_id (per-key attribution).

    Values look like "{namespace}_{dns_name(key_prefix)}"; match the part
    after the first "_" against dns_name(key_prefix) (namespace-agnostic).
    Resolution failure degrades to key_id=None (best-effort attribution;
    metering first, same philosophy as the Redis-failure degrade).
    """
    names = {e.consumer_name for e in fresh if e.consumer_name and not e.key_id}
    if not names:
        return
    ws_ids = {e.workspace_id for e in fresh}
    keys = (
        (await session.scalars(select(ApiKey).where(ApiKey.workspace_id.in_(ws_ids))))
        .unique()
        .all()
    )
    by_dns = {dns_name(k.key_prefix): k.id for k in keys}
    for e in fresh:
        if not (e.consumer_name and not e.key_id):
            continue
        suffix = e.consumer_name.split("_", 1)[-1]
        e.key_id = by_dns.get(suffix)
        if e.key_id is None:
            log.warning(
                "usage event consumer_name %r matched no key of ws=%s — unattributed",
                e.consumer_name, e.workspace_id,
            )


async def ingest_events(session: AsyncSession, batch: UsageBatchIn) -> IngestResult:
    """Insert events, skipping event_ids already present (idempotent dedupe)."""
    event_ids = [e.event_id for e in batch.events]
    existing = set(
        await session.scalars(select(UsageEvent.event_id).where(UsageEvent.event_id.in_(event_ids)))
    )
    fresh = [e for e in batch.events if e.event_id not in existing]
    if fresh:
        await _resolve_key_ids(session, fresh)
    if fresh:
        session.add_all(
            UsageEvent(
                event_id=e.event_id,
                ts=e.ts,
                tenant_id=e.tenant_id,
                workspace_id=e.workspace_id,
                key_id=e.key_id,
                capability_id=e.capability_id,
                capability_version=e.capability_version,
                dimension=e.dimension,
                quantity=e.quantity,
                latency_ms=e.latency_ms,
                status_code=e.status_code,
                trace_id=e.trace_id,
            )
            for e in fresh
        )
        await session.commit()
    return IngestResult(
        accepted=len(fresh), duplicated=len(batch.events) - len(fresh), fresh=fresh
    )


def to_ws_message(batch: UsageBatchIn) -> dict[str, Any]:
    """Serialize for the JSON endpoint (kept explicit for logging)."""
    return {"count": len(batch.events)}
