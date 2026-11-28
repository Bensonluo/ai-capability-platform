"""Capability administration: register, version, promote, rollback.

Promote gate: staging→canary→ga; eval_baseline must be present before canary/ga.
On promote-to-ga the previous ga version is demoted to deprecated (rollback target).
"""

import re
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_gateway_provider, require_admin
from app.gateway.providers.base import GatewayProvider, RouteSpec
from app.models import (
    AuditLog,
    Capability,
    CapabilityCategory,
    CapabilityStatus,
    CapabilityVersion,
    EvalRun,
    VersionStatus,
)
from app.services.backends import ADAPTER_PORT, adapter_service_name, ensure_primary_backend
from app.services.eval_runner import latest_passing_run, run_eval

router = APIRouter(prefix="/api/v1", tags=["capabilities"], dependencies=[Depends(require_admin)])

# Allowed forward transitions
PROMOTE_FLOW: dict[VersionStatus, set[VersionStatus]] = {
    VersionStatus.dev: {VersionStatus.staging},
    VersionStatus.staging: {VersionStatus.canary},
    VersionStatus.canary: {VersionStatus.ga},
    VersionStatus.ga: set(),
    VersionStatus.deprecated: set(),
}
STEP_BACK: dict[VersionStatus, VersionStatus] = {
    VersionStatus.ga: VersionStatus.canary,
    VersionStatus.canary: VersionStatus.staging,
}


class CapabilityCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9][a-z0-9-]*$")
    display_name: str = Field(min_length=1, max_length=200)
    category: CapabilityCategory
    owner_team: str = ""
    owner_contact: str = ""
    description: str = ""
    upstream_service: str | None = None  # defaults to slug
    upstream_port: int = 3000
    # dimension -> unit price (CNY), e.g. {"image_count": 0.05}; None = unpriced
    pricing: dict[str, float] | None = None
    # interaction mode: sync / stream / async-job
    interaction: Literal["sync", "stream", "async-job"] = "sync"
    # implementation status: real | mock
    implementation: Literal["real", "mock"] = "mock"

    @field_validator("upstream_service")
    @classmethod
    def _upstream_is_service_or_url(cls, v: str | None) -> str | None:
        """upstream_service is a bare K8s Service name (DNS-1123) or an
        http(s):// URL for an external compute endpoint (cloud GPU / bare API).
        URL upstreams are served through the platform adapter."""
        if not v:
            return v
        if v.startswith(("http://", "https://")):
            if not re.fullmatch(r"https?://[A-Za-z0-9._~-]+(:\d{1,5})?(/.*)?", v):
                raise ValueError("upstream_service URL must be http(s)://host[:port][/path]")
            return v
        name = v.lower().replace("_", "-")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name):
            raise ValueError(
                "upstream_service must be an in-cluster Service name (DNS-1123) "
                "or an http(s):// external endpoint URL"
            )
        return name


class CapabilityUpdate(BaseModel):
    """Partial capability update: pricing / description / ownership."""

    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    owner_team: str | None = None
    owner_contact: str | None = None
    description: str | None = None
    pricing: dict[str, float] | None = None
    clear_pricing: bool = False  # true = clear pricing (distinct from no-change)
    interaction: Literal["sync", "stream", "async-job"] | None = None
    implementation: Literal["real", "mock"] | None = None


class VersionCreate(BaseModel):
    version: str = Field(min_length=1, max_length=50)
    image: str = ""
    git_sha: str = ""
    contract: dict[str, Any] | None = None
    eval_baseline: dict[str, Any] | None = None
    loadtest_evidence: dict[str, Any] | None = None


class PromoteIn(BaseModel):
    canary_weight: int = Field(default=100, ge=0, le=100)


class SampleIn(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)


class EvalRunIn(BaseModel):
    dataset: list[SampleIn] = Field(min_length=1, max_length=100)
    # pass threshold: average match rate >= threshold (default 1.0)
    threshold: float = Field(default=1.0, gt=0, le=1)


class EvalRunOut(BaseModel):
    id: int
    version_id: int
    sample_count: int
    error_count: int
    passed: bool
    metrics: dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}


class VersionOut(BaseModel):
    id: int
    capability_id: int
    version: str
    status: VersionStatus
    image: str
    git_sha: str
    has_eval_baseline: bool

    model_config = {"from_attributes": True}

    @classmethod
    def from_version(cls, v: CapabilityVersion) -> "VersionOut":
        return cls(
            id=v.id,
            capability_id=v.capability_id,
            version=v.version,
            status=v.status,
            image=v.image,
            git_sha=v.git_sha,
            has_eval_baseline=v.eval_baseline is not None,
        )


async def _audit(db: AsyncSession, action: str, target: str, target_id: int, detail: dict) -> None:
    db.add(
        AuditLog(
            actor="admin",
            action=action,
            target_type=target,
            target_id=str(target_id),
            detail=detail,
        )
    )


@router.post("/capabilities", status_code=201)
async def create_capability(
    body: CapabilityCreate,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> dict[str, Any]:
    dup = (await db.scalars(select(Capability).where(Capability.slug == body.slug))).first()
    if dup is not None:
        raise HTTPException(status_code=409, detail="slug already registered")
    upstream = body.upstream_service or body.slug
    # External endpoint: gateway routes target the platform adapter; the real
    # URL lives on the primary backend row (source of truth for adapter/prober).
    if upstream.startswith(("http://", "https://")):
        stored_service, stored_port = adapter_service_name(body.slug), ADAPTER_PORT
    else:
        stored_service, stored_port = upstream, body.upstream_port
    cap = Capability(
        slug=body.slug,
        display_name=body.display_name,
        category=body.category,
        owner_team=body.owner_team,
        owner_contact=body.owner_contact,
        description=body.description,
        status=CapabilityStatus.dev,
        upstream_service=stored_service,
        upstream_port=stored_port,
        pricing=body.pricing,
        interaction=body.interaction,
        implementation=body.implementation,
    )
    db.add(cap)
    await db.flush()
    # Primary execution point: one row per schedulable backend; more rows can
    # be added via the backends API (extra cards, cloud instances). Pass the
    # raw upstream (pre-rewrite) so the URL lands on the backend row.
    await ensure_primary_backend(db, cap, upstream=upstream)
    provider.upsert_route(
        cap,
        RouteSpec(
            slug=cap.slug,
            upstream_service=cap.upstream_service,
            upstream_port=cap.upstream_port,
        ),
    )
    await _audit(db, "capability.create", "capability", cap.id, {"slug": cap.slug})
    await db.commit()
    return {"id": cap.id, "slug": cap.slug}


@router.patch("/capabilities/{slug}")
async def update_capability(
    slug: str, body: CapabilityUpdate, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Partial capability update; changes audited."""
    cap = (await db.scalars(select(Capability).where(Capability.slug == slug))).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    changed: dict[str, Any] = {}
    if body.display_name is not None:
        cap.display_name = body.display_name
        changed["display_name"] = body.display_name
    if body.owner_team is not None:
        cap.owner_team = body.owner_team
        changed["owner_team"] = body.owner_team
    if body.owner_contact is not None:
        cap.owner_contact = body.owner_contact
        changed["owner_contact"] = body.owner_contact
    if body.description is not None:
        cap.description = body.description
        changed["description"] = body.description
    if body.clear_pricing:
        cap.pricing = None
        changed["pricing"] = None
    elif body.pricing is not None:
        cap.pricing = body.pricing
        changed["pricing"] = body.pricing
    if body.interaction is not None:
        cap.interaction = body.interaction
        changed["interaction"] = body.interaction
    if body.implementation is not None:
        cap.implementation = body.implementation
        changed["implementation"] = body.implementation
    if not changed:
        raise HTTPException(status_code=422, detail="no fields to update")
    await _audit(db, "capability.update", "capability", cap.id, {"slug": slug, **changed})
    await db.commit()
    return {"id": cap.id, "slug": cap.slug, "pricing": cap.pricing}


@router.post("/capabilities/{slug}/versions", status_code=201, response_model=VersionOut)
async def create_version(
    slug: str, body: VersionCreate, db: AsyncSession = Depends(get_db)
) -> VersionOut:
    cap = (await db.scalars(select(Capability).where(Capability.slug == slug))).first()
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    dup = (
        await db.scalars(
            select(CapabilityVersion).where(
                CapabilityVersion.capability_id == cap.id,
                CapabilityVersion.version == body.version,
            )
        )
    ).first()
    if dup is not None:
        raise HTTPException(status_code=409, detail="version already exists")
    v = CapabilityVersion(
        capability_id=cap.id,
        version=body.version,
        image=body.image,
        git_sha=body.git_sha,
        contract=body.contract,
        eval_baseline=body.eval_baseline,
        loadtest_evidence=body.loadtest_evidence,
        status=VersionStatus.dev,
    )
    db.add(v)
    await db.flush()
    await _audit(db, "version.create", "capability_version", v.id, {"version": v.version})
    await db.commit()
    await db.refresh(v)
    return VersionOut.from_version(v)


async def _load_version(db: AsyncSession, version_id: int) -> CapabilityVersion:
    v = await db.get(CapabilityVersion, version_id)
    if v is None:
        raise HTTPException(status_code=404, detail="version not found")
    return v


@router.post("/versions/{version_id}/eval-runs", status_code=201, response_model=EvalRunOut)
async def create_eval_run(
    version_id: int, body: EvalRunIn, db: AsyncSession = Depends(get_db)
) -> EvalRunOut:
    """Run one eval round against the upstream; persist + audit."""
    v = await _load_version(db, version_id)
    cap = await db.get(Capability, v.capability_id)
    if cap is None:
        raise HTTPException(status_code=404, detail="capability not found")
    run = await run_eval(
        db,
        v,
        cap,
        [{"input": s.input, "expected": s.expected} for s in body.dataset],
        threshold=body.threshold,
    )
    await _audit(
        db,
        "version.eval_run",
        "capability_version",
        v.id,
        {
            "run_id": run.id,
            "passed": run.passed,
            "samples": run.sample_count,
            "error_count": run.error_count,
            "avg_field_match_rate": run.metrics["avg_field_match_rate"],
        },
    )
    await db.commit()
    await db.refresh(run)
    return EvalRunOut.model_validate(run)


@router.post("/versions/{version_id}/loadtest", status_code=201)
async def submit_loadtest(
    version_id: int, body: dict[str, Any], db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """Submit load-test evidence (rps/p99/error rate); stored + audited."""
    v = await _load_version(db, version_id)
    if not body.get("rps") or not body.get("p99_ms"):
        raise HTTPException(status_code=422, detail="loadtest evidence requires rps + p99_ms")
    v.loadtest_evidence = body
    await _audit(db, "version.loadtest", "capability_version", v.id,
                 {"rps": body["rps"], "p99_ms": body["p99_ms"], "error_rate": body.get("error_rate", 0)})
    await db.commit()
    return {"version_id": v.id, "loadtest_evidence": body}


@router.get("/versions/{version_id}/loadtest")
async def get_loadtest(version_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    v = await _load_version(db, version_id)
    return v.loadtest_evidence or {}


@router.get("/versions/{version_id}/eval-runs", response_model=list[EvalRunOut])
async def list_eval_runs(version_id: int, db: AsyncSession = Depends(get_db)) -> list[EvalRunOut]:
    """Eval history, newest first."""
    from sqlalchemy import select

    v = await _load_version(db, version_id)
    rows = (
        await db.scalars(
            select(EvalRun)
            .where(EvalRun.version_id == v.id)
            .order_by(EvalRun.id.desc())
            .limit(50)
        )
    ).all()
    return [EvalRunOut.model_validate(r) for r in rows]


@router.post("/versions/{version_id}/promote", response_model=VersionOut)
async def promote_version(
    version_id: int,
    body: PromoteIn,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> VersionOut:
    v = await _load_version(db, version_id)
    allowed = PROMOTE_FLOW[v.status]
    if not allowed:
        raise HTTPException(
            status_code=409, detail=f"cannot promote from status {v.status.value}"
        )
    target = next(iter(allowed))  # single forward step per state
    # Eval gate: manual eval_baseline or a passing run (either suffices)
    if (
        target in (VersionStatus.canary, VersionStatus.ga)
        and v.eval_baseline is None
        and await latest_passing_run(db, v.id) is None
    ):
        raise HTTPException(
                status_code=422,
                detail="eval evidence required before canary/ga promotion: "
                "upload eval_baseline or run a passing eval (POST /versions/{id}/eval-runs)",
            )
    # GA additionally requires load-test evidence; canary does not
    if target == VersionStatus.ga and v.loadtest_evidence is None:
        raise HTTPException(
            status_code=422,
            detail="loadtest evidence required before GA promotion: "
            "POST /versions/{id}/loadtest with rps/p99_ms/error_rate",
        )
    # Only one ga at a time: demote the previous ga to deprecated (rollback target)
    if target == VersionStatus.ga:
        siblings = (
            await db.scalars(
                select(CapabilityVersion).where(
                    CapabilityVersion.capability_id == v.capability_id,
                    CapabilityVersion.id != v.id,
                    CapabilityVersion.status == VersionStatus.ga,
                )
            )
        ).all()
        for sib in siblings:
            sib.status = VersionStatus.deprecated

    v.status = target
    cap = await db.get(Capability, v.capability_id)
    if cap is not None:
        cap.status = (
            CapabilityStatus.ga if target == VersionStatus.ga else CapabilityStatus.canary
        )
        provider.upsert_route(
            cap,
            RouteSpec(
                slug=cap.slug,
                upstream_service=cap.upstream_service,
                upstream_port=cap.upstream_port,
                canary_weight=body.canary_weight,
            ),
        )
    await _audit(
        db,
        "version.promote",
        "capability_version",
        v.id,
        {"to": target.value, "canary_weight": body.canary_weight},
    )
    await db.commit()
    await db.refresh(v)
    return VersionOut.from_version(v)


@router.post("/versions/{version_id}/rollback", response_model=VersionOut)
async def rollback_version(
    version_id: int,
    db: AsyncSession = Depends(get_db),
    provider: GatewayProvider = Depends(get_gateway_provider),
) -> VersionOut:
    """Step the version back one state; if it was ga, restore the latest deprecated
    sibling to ga so traffic returns to the previous release."""
    v = await _load_version(db, version_id)
    if v.status not in STEP_BACK:
        raise HTTPException(status_code=409, detail=f"cannot roll back from {v.status.value}")
    was_ga = v.status == VersionStatus.ga
    v.status = STEP_BACK[v.status]
    if was_ga:
        prev = (
            await db.scalars(
                select(CapabilityVersion)
                .where(
                    CapabilityVersion.capability_id == v.capability_id,
                    CapabilityVersion.id != v.id,
                    CapabilityVersion.status == VersionStatus.deprecated,
                )
                .order_by(CapabilityVersion.id.desc())
            )
        ).first()
        if prev is not None:
            prev.status = VersionStatus.ga
    cap = await db.get(Capability, v.capability_id)
    if cap is not None:
        provider.upsert_route(
            cap,
            RouteSpec(
                slug=cap.slug,
                upstream_service=cap.upstream_service,
                upstream_port=cap.upstream_port,
            ),
        )
    await _audit(db, "version.rollback", "capability_version", v.id, {"to": v.status.value})
    await db.commit()
    await db.refresh(v)
    return VersionOut.from_version(v)
