"""Admin auth tests: single login, gate enforcement, throttle.

CAP_ADMIN_PASSWORD unset disables the gate (other test files use admin
APIs without login); this file enables it via monkeypatch env.
"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
import app.api.auth as auth_mod
import app.services.auth as svc_auth
from app.gateway.providers.base import InMemoryGatewayProvider
from app.api.deps import get_gateway_provider, set_gateway_provider
from app.main import app
from app.models.base import Base
from app.services.auth import LoginThrottle, issue_token, verify_token


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    provider = InMemoryGatewayProvider()
    set_gateway_provider(provider)
    app.dependency_overrides[get_gateway_provider] = lambda: provider

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.clear()
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setenv("CAP_ADMIN_PASSWORD", "pw-secret-123")
    monkeypatch.setenv("CAP_SESSION_SECRET", "sig-secret")


async def _register_capability(client, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return await client.post(
        "/api/v1/capabilities",
        json={"slug": "cv-auth", "display_name": "CV A", "category": "cv"},
        headers=headers,
    )


async def test_enforcement_off_by_default(client):
    """Gate disabled when admin_password is unset."""
    assert svc_auth.auth_enforced() is False
    r = await _register_capability(client)
    assert r.status_code == 201
    # login endpoint returns 503 when unconfigured
    r2 = await client.post("/api/v1/auth/login", json={"password": "x"})
    assert r2.status_code == 503


async def test_gate_401_without_token(client, enforced):
    r = await _register_capability(client)
    assert r.status_code == 401
    assert "login" in r.json()["detail"]


async def test_login_and_token_roundtrip(client, enforced):
    # wrong password
    r = await client.post("/api/v1/auth/login", json={"password": "wrong"})
    assert r.status_code == 401
    # correct password -> token
    r2 = await client.post("/api/v1/auth/login", json={"password": "pw-secret-123"})
    assert r2.status_code == 200, r2.text
    token = r2.json()["token"]
    assert r2.json()["expires_at"] > 0
    # token works
    r3 = await _register_capability(client, token=token)
    assert r3.status_code == 201
    # me / logout
    r4 = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r4.json() == {"role": "admin", "username": "admin"}
    r5 = await client.post("/api/v1/auth/logout")
    assert r5.json()["ok"] is True


async def test_invalid_and_tampered_tokens(client, enforced):
    r = await _register_capability(client, token="v1.bogus.bogus")
    assert r.status_code == 401
    # tampered payload (signature mismatch)
    tok = issue_token("other-secret").raw
    r2 = await _register_capability(client, token=tok)
    assert r2.status_code == 401
    # correctly signed but expired
    import time
    from app.services.auth import _b64, _unb64, TOKEN_PREFIX
    import json as _json
    import hashlib as _h
    import hmac as _hmac

    payload = {"iat": int(time.time()) - 100, "exp": int(time.time()) - 50}
    body = _b64(_json.dumps(payload).encode())
    sig = _hmac.new(b"sig-secret", body.encode(), _h.sha256).digest()
    expired = f"{TOKEN_PREFIX}{body}.{_b64(sig)}"
    assert verify_token(expired, "sig-secret") is False
    r3 = await _register_capability(client, token=expired)
    assert r3.status_code == 401


async def test_login_lockout_after_failures(client, enforced, monkeypatch):
    th = LoginThrottle(3, 60)
    monkeypatch.setattr(auth_mod, "get_throttle", lambda: th)
    # first 2 failures 401; 3rd triggers lockout (429); correct password also 429
    for _ in range(2):
        r = await client.post("/api/v1/auth/login", json={"password": "wrong"})
        assert r.status_code == 401
    r_lock = await client.post("/api/v1/auth/login", json={"password": "wrong"})
    assert r_lock.status_code == 429
    r2 = await client.post("/api/v1/auth/login", json={"password": "pw-secret-123"})
    assert r2.status_code == 429


async def test_token_issued_before_secret_rotation_invalidated(client):
    """Revocation: rotating session_secret invalidates all old tokens."""
    tok = issue_token("old-secret").raw
    assert verify_token(tok, "old-secret") is True
    assert verify_token(tok, "new-secret") is False
