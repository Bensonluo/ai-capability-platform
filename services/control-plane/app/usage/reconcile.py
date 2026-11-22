"""Gateway reconcile (§3.3) — rebuild APISIX state from the DB source of truth.

Runs at startup and on demand (`POST /ops/reconcile`): after etcd loss or a
gateway rebuild, every active key consumer and capability route is re-synced.
Keys whose plaintext was never encrypted (no Fernet secret configured) or that
no longer decrypt are counted as skipped — they need a manual rotate, not a
silent drop.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.providers.base import GatewayProvider, RouteSpec
from app.models import ApiKey, ApiKeyStatus, Capability, Subscription, SubscriptionStatus
from app.services.keys import KeyCipher


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    keys_synced: int
    keys_skipped: int
    routes_synced: int


def _tightest_quotas(
    subs: list[Subscription],
) -> dict[int, tuple[int | None, int | None]]:
    """workspace_id → (min quota_rpm, min quota_concurrency) of its active subs.

    # A workspace may subscribe to multiple capabilities; keys are workspace-level,
    # so the tightest quotas across subscriptions apply. No subscriptions -> unlimited.
    """
    best: dict[int, list[int]] = {}
    conc: dict[int, list[int]] = {}
    for sub in subs:
        if sub.status != SubscriptionStatus.active:
            continue
        best.setdefault(sub.workspace_id, []).append(sub.quota_rpm)
        conc.setdefault(sub.workspace_id, []).append(sub.quota_concurrency)
    return {
        ws: (min(best[ws]), min(conc[ws]))
        for ws in best
        if best[ws] and conc[ws]
    }


async def effective_quotas(
    session: AsyncSession, workspace_id: int
) -> tuple[int | None, int | None]:
    """Tightest active-subscription quotas for one workspace.

    Called on key create/rotate so new keys carry limits from the first
    second (otherwise they wait for reconcile).
    """
    subs = list(
        await session.scalars(
            select(Subscription).where(Subscription.workspace_id == workspace_id)
        )
    )
    return _tightest_quotas(subs).get(workspace_id, (None, None))


async def resync_workspace_keys(
    session: AsyncSession,
    provider: GatewayProvider,
    cipher: KeyCipher,
    workspace_id: int,
) -> int:
    """Re-push all active-key consumers for a workspace with the latest quotas.

    Called after subscription create/patch so quota changes take effect
    immediately. Returns the number of re-pushed keys.
    """
    subs = list(
        await session.scalars(
            select(Subscription).where(Subscription.workspace_id == workspace_id)
        )
    )
    rpm, conc = _tightest_quotas(subs).get(workspace_id, (None, None))
    keys = (
        (
            await session.scalars(
                select(ApiKey).where(
                    ApiKey.workspace_id == workspace_id,
                    ApiKey.status == ApiKeyStatus.active,
                )
            )
        )
        .unique()
        .all()
    )
    synced = 0
    for key in keys:
        plaintext = cipher.decrypt(key.key_encrypted) if key.key_encrypted else None
        if plaintext is None:
            continue
        provider.sync_key(plaintext, key.key_prefix, quota_rpm=rpm, quota_concurrency=conc)
        synced += 1
    return synced


async def reconcile_gateway(
    session: AsyncSession, provider: GatewayProvider, cipher: KeyCipher
) -> ReconcileResult:
    """Push all active key consumers + capability routes to the gateway provider."""
    active_keys = (
        (await session.scalars(select(ApiKey).where(ApiKey.status == ApiKeyStatus.active)))
        .unique()
        .all()
    )
    subs = list(await session.scalars(select(Subscription)))
    quotas = _tightest_quotas(subs)
    keys_synced = 0
    keys_skipped = 0
    for key in active_keys:
        plaintext = cipher.decrypt(key.key_encrypted) if key.key_encrypted else None
        if plaintext is None:
            keys_skipped += 1
            continue
        rpm, conc = quotas.get(key.workspace_id, (None, None))
        provider.sync_key(plaintext, key.key_prefix, quota_rpm=rpm, quota_concurrency=conc)
        keys_synced += 1

    capabilities = (await session.scalars(select(Capability))).unique().all()
    for capability in capabilities:
        provider.upsert_route(
            capability,
            RouteSpec(
                slug=capability.slug,
                upstream_service=capability.upstream_service,
                upstream_port=capability.upstream_port,
            ),
        )
    return ReconcileResult(
        keys_synced=keys_synced,
        keys_skipped=keys_skipped,
        routes_synced=len(capabilities),
    )
