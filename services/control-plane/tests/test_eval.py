"""Eval runner tests: live evaluation, audit trail, promote gate.

Upstream calls are stubbed via the eval_runner seam.
"""

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.models
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models import AuditLog, EvalRun
from app.models.base import Base


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'eval.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    app.dependency_overrides[get_gateway_provider] = lambda: provider

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            ac.provider = provider  # type: ignore[attr-defined]
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def _setup_version(client) -> int:
    r = await client.post(
        "/api/v1/capabilities",
        json={
            "slug": "cv-eval",
            "display_name": "CV Eval",
            "category": "cv",
            "upstream_service": "cv-eval-svc",
            "upstream_port": 3000,
        },
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/v1/capabilities/cv-eval/versions",
        json={"version": "0.1.0", "image": "img:0.1.0"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _stub_upstream(monkeypatch, responses: list[httpx.Response]) -> list[dict]:
    """Replace the eval_runner seam: replay canned responses in order, record calls."""
    import app.services.eval_runner as er

    calls: list[dict] = []

    async def fake_post(url, payload):
        calls.append({"url": url, "json": payload})
        return responses.pop(0)

    monkeypatch.setattr(er, "_post_json", fake_post)
    return calls


RESP_OK = httpx.Response(
    200,
    json={"order_no": "A123", "total_amount": 12.5, "boxes": [{"label": "order_no"}]},
    request=httpx.Request("POST", "http://x/predict"),
)


async def test_eval_run_pass_and_audit(client, monkeypatch):
    vid = await _setup_version(client)
    calls = _stub_upstream(monkeypatch, [RESP_OK])

    r = await client.post(
        f"/api/v1/versions/{vid}/eval-runs",
        json={
            "dataset": [
                {"input": {"image_b64": "xxxx"}, "expected": {"order_no": "A123", "total_amount": 12.5}}
            ]
        },
    )
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["passed"] is True
    assert run["sample_count"] == 1
    assert run["error_count"] == 0
    assert run["metrics"]["avg_field_match_rate"] == 1.0
    assert run["metrics"]["samples"][0]["matched_keys"] == ["order_no", "total_amount"]
    # stub hit: request goes to the upstream Service address
    assert calls[0]["url"] == "http://cv-eval-svc:3000/predict"
    assert calls[0]["json"] == {"image_b64": "xxxx"}

    # audit recorded
    async with db_mod.get_session_factory()() as session:
        audits = (
            (await session.scalars(select(AuditLog).where(AuditLog.action == "version.eval_run")))
        ).all()
        assert len(audits) == 1
        assert audits[0].detail["passed"] is True
        assert audits[0].target_id == str(vid)
        # GET list visible
    r2 = await client.get(f"/api/v1/versions/{vid}/eval-runs")
    assert r2.status_code == 200
    assert len(r2.json()) == 1


async def test_eval_run_mismatch_and_error(client, monkeypatch):
    vid = await _setup_version(client)
    responses = [
        httpx.Response(
            200,
            json={"order_no": "WRONG", "total_amount": 12.5},
            request=httpx.Request("POST", "http://x/predict"),
        ),
        httpx.Response(500, request=httpx.Request("POST", "http://x/predict")),
    ]
    _stub_upstream(monkeypatch, responses)

    r = await client.post(
        f"/api/v1/versions/{vid}/eval-runs",
        json={
            "dataset": [
                {"input": {}, "expected": {"order_no": "A123"}},
                {"input": {}, "expected": {"order_no": "A123"}},
            ]
        },
    )
    assert r.status_code == 201
    run = r.json()
    assert run["passed"] is False
    assert run["error_count"] == 1
    assert run["metrics"]["samples"][0]["mismatched_keys"] == ["order_no"]
    assert run["metrics"]["samples"][1]["error"] == "upstream HTTP 500"
    # sample 0 mismatch -> rate 0; sample 1 error -> rate 0
    assert run["metrics"]["avg_field_match_rate"] == 0.0


async def test_eval_run_empty_dataset_rejected(client):
    vid = await _setup_version(client)
    r = await client.post(f"/api/v1/versions/{vid}/eval-runs", json={"dataset": []})
    assert r.status_code == 422


async def test_promote_gate_accepts_passing_eval_run(client, monkeypatch):
    """No manual baseline but a passing run -> gate opens; failing run -> 422."""
    vid = await _setup_version(client)
    # dev -> staging needs no eval
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 200
    # staging -> canary: no evidence -> 422
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 422

    # failing run does not open the gate
    responses = [httpx.Response(500, request=httpx.Request("POST", "http://x/predict"))]
    _stub_upstream(monkeypatch, responses)
    r = await client.post(
        f"/api/v1/versions/{vid}/eval-runs", json={"dataset": [{"input": {}, "expected": {}}]}
    )
    assert r.json()["passed"] is False
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 422

    # passing run opens the gate
    responses = [RESP_OK]
    _stub_upstream(monkeypatch, responses)
    r = await client.post(
        f"/api/v1/versions/{vid}/eval-runs",
        json={"dataset": [{"input": {}, "expected": {"order_no": "A123"}}]},
    )
    assert r.json()["passed"] is True
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "canary"


async def test_baseline_still_satisfies_gate(client):
    """Backward compat: the manual eval_baseline path still works."""
    r = await client.post(
        "/api/v1/capabilities",
        json={"slug": "cv-base", "display_name": "CV B", "category": "cv"},
    )
    assert r.status_code == 201
    r = await client.post(
        "/api/v1/capabilities/cv-base/versions",
        json={"version": "0.1.0", "eval_baseline": {"accuracy": 0.97}},
    )
    vid = r.json()["id"]
    await client.post(f"/api/v1/versions/{vid}/promote", json={})
    r = await client.post(f"/api/v1/versions/{vid}/promote", json={})
    assert r.status_code == 200
