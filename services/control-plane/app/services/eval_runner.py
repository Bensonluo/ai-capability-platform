"""Version eval runner: live-sample evaluation against the version upstream.

Supports top-level keys and the fields[{name,value}] contract; money
fields compare numerically (1-cent tolerance). passed = zero errors and
average match rate >= threshold (default 1.0).
"""

import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Capability, CapabilityVersion, EvalRun

MAX_SAMPLES = 100
REQUEST_TIMEOUT_S = 10.0


@dataclass
class SampleResult:
    index: int
    match_rate: float
    matched_keys: list[str]
    mismatched_keys: list[str]
    missing_keys: list[str]
    latency_ms: float
    error: str | None = None


def _response_view(response: dict) -> dict:
    """Comparable view: top-level keys plus flattened fields[{name,value}]."""
    view = dict(response)
    fields = response.get("fields")
    if isinstance(fields, list):
        for item in fields:
            if isinstance(item, dict) and "name" in item and "value" in item:
                view.setdefault(item["name"], item["value"])
    return view


def _value_equal(got: Any, want: Any) -> bool:
    """Money fields compare numerically (1-cent tolerance)."""
    try:
        return abs(float(got) - float(want)) <= 0.011
    except (TypeError, ValueError):
        return got == want


def _compare(expected: dict, response: dict) -> tuple[float, list[str], list[str], list[str]]:
    """Exact key comparison -> (rate, matched, mismatched, missing)."""
    view = _response_view(response)
    matched, mismatched, missing = [], [], []
    for key, want in expected.items():
        if key not in view:
            missing.append(key)
        elif _value_equal(view[key], want):
            matched.append(key)
        else:
            mismatched.append(key)
    total = len(expected)
    rate = len(matched) / total if total else 1.0
    return rate, matched, mismatched, missing


async def _post_json(url: str, payload: dict) -> httpx.Response:
    """Upstream call seam (tests monkeypatch this)."""
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
        return await client.post(url, json=payload)


async def run_eval(
    db: AsyncSession,
    version: CapabilityVersion,
    cap: Capability,
    dataset: list[dict],
    threshold: float = 1.0,
) -> EvalRun:
    """Run one eval round; caller commits with the audit row."""
    if not dataset:
        raise ValueError("dataset must not be empty")
    if len(dataset) > MAX_SAMPLES:
        raise ValueError(f"dataset too large (max {MAX_SAMPLES})")

    url = f"http://{cap.upstream_service}:{cap.upstream_port}/predict"

    samples: list[SampleResult] = []
    for i, sample in enumerate(dataset):
        expected = sample.get("expected") or {}
        try:
            start = time.perf_counter()
            resp = await _post_json(url, sample.get("input") or {})
            latency_ms = (time.perf_counter() - start) * 1000
            if resp.status_code != 200:
                samples.append(
                    SampleResult(i, 0.0, [], [], [], latency_ms,
                                 error=f"upstream HTTP {resp.status_code}")
                )
                continue
            body = resp.json()
            rate, matched, mismatched, missing = _compare(expected, body)
            samples.append(SampleResult(i, rate, matched, mismatched, missing, latency_ms))
        except httpx.HTTPError as e:
            samples.append(
                SampleResult(i, 0.0, [], [], [], 0.0, error=f"upstream unreachable: {e}")
            )

    error_count = sum(1 for s in samples if s.error)
    avg_rate = sum(s.match_rate for s in samples) / len(samples)
    passed = error_count == 0 and avg_rate >= threshold
    latencies = [s.latency_ms for s in samples]
    metrics = {
        "avg_field_match_rate": round(sum(s.match_rate for s in samples) / len(samples), 4),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2),
        "max_latency_ms": round(max(latencies), 2),
        "samples": [
            {
                "index": s.index,
                "match_rate": s.match_rate,
                "matched_keys": s.matched_keys,
                "mismatched_keys": s.mismatched_keys,
                "missing_keys": s.missing_keys,
                "latency_ms": round(s.latency_ms, 2),
                "error": s.error,
            }
            for s in samples
        ],
    }
    run = EvalRun(
        version_id=version.id,
        sample_count=len(samples),
        error_count=error_count,
        passed=passed,
        metrics=metrics,
    )
    db.add(run)
    await db.flush()
    return run


async def latest_passing_run(db: AsyncSession, version_id: int) -> EvalRun | None:
    """Latest passing run for this version (promotion-gate evidence)."""
    from sqlalchemy import select

    return (
        await db.scalars(
            select(EvalRun)
            .where(EvalRun.version_id == version_id, EvalRun.passed.is_(True))
            .order_by(EvalRun.id.desc())
        )
    ).first()
