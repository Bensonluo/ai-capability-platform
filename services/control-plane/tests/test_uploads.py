"""Presigned direct-upload tests: SigV4 correctness (AWS test vector),
unconfigured degradation, endpoint contract."""

import uuid
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db as db_mod
from app.api.deps import set_gateway_provider
from app.gateway.providers.base import InMemoryGatewayProvider
from app.main import app
from app.models.base import Base
from app.services.objectstore import presign_s3_url, presign_upload

# AWS SigV4 documentation test vector (presigned URL example, GET /test.txt):
# docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html.
# Signature cross-verified byte-identical against botocore's S3SigV4QueryAuth
# (the signer AWS SDKs use for S3 presigned URLs) at the same fixed timestamp.
VECTOR = {
    "method": "GET",
    "host": "examplebucket.s3.amazonaws.com",
    "path": "/test.txt",
    "region": "us-east-1",
    "access_key": "AKIAIOSFODNN7EXAMPLE",
    "secret_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "expires_s": 86400,
    "when": datetime(2013, 5, 24, tzinfo=UTC),
    "signature": "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404",
}


def test_sigv4_matches_aws_test_vector():
    """Hand-rolled SigV4 is only trustworthy if it reproduces AWS's own example."""
    url = presign_s3_url(
        method=VECTOR["method"],
        host=VECTOR["host"],
        path=VECTOR["path"],
        region=VECTOR["region"],
        access_key=VECTOR["access_key"],
        secret_key=VECTOR["secret_key"],
        expires_s=VECTOR["expires_s"],
        when=VECTOR["when"],
    )
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert qs["X-Amz-Signature"][0] == VECTOR["signature"]
    assert qs["X-Amz-Algorithm"][0] == "AWS4-HMAC-SHA256"
    assert qs["X-Amz-Date"][0] == "20130524T000000Z"
    assert qs["X-Amz-Expires"][0] == "86400"
    assert (
        qs["X-Amz-Credential"][0]
        == "AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request"
    )
    assert parsed.path == "/test.txt"


def test_presign_upload_virtual_host_and_path_style():
    common = {
        "endpoint": "oss-cn-hangzhou.aliyuncs.com",
        "bucket": "cap-bucket",
        "object_key": "cap-uploads/k1/20261129/abc/clip.mp4",
        "region": "us-east-1",
        "access_key": "AKID",
        "secret_key": "secret",
        "ttl_s": 600,
        "when": datetime(2026, 11, 29, tzinfo=UTC),
    }
    vhost = urlparse(presign_upload(**common))
    assert vhost.hostname == "cap-bucket.oss-cn-hangzhou.aliyuncs.com"
    assert vhost.path == "/cap-uploads/k1/20261129/abc/clip.mp4"
    path_style = urlparse(presign_upload(**common, path_style=True))
    assert path_style.hostname == "oss-cn-hangzhou.aliyuncs.com"
    assert path_style.path == "/cap-bucket/cap-uploads/k1/20261129/abc/clip.mp4"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'up.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod._engine = engine
    db_mod._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    set_gateway_provider(InMemoryGatewayProvider())

    # object store configured for this test run
    monkeypatch.setenv("CAP_OBJECT_STORE_ENDPOINT", "oss-cn-hangzhou.aliyuncs.com")
    monkeypatch.setenv("CAP_OBJECT_STORE_BUCKET", "cap-bucket")
    monkeypatch.setenv("CAP_OBJECT_STORE_ACCESS_KEY", "AKID-test")
    monkeypatch.setenv("CAP_OBJECT_STORE_SECRET_KEY", "secret-test")

    from tests.test_tasks import _seed  # reuse the standard seed

    async with db_mod.get_session_factory()() as session:
        plaintext, _ = await _seed(session)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac, plaintext
    finally:
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod.reset_engine()


async def test_create_upload_unconfigured_503(tmp_path, monkeypatch):
    """No object store configured -> explicit 503, not a broken URL."""
    for var in ("CAP_OBJECT_STORE_ENDPOINT", "CAP_OBJECT_STORE_BUCKET",
                "CAP_OBJECT_STORE_ACCESS_KEY", "CAP_OBJECT_STORE_SECRET_KEY"):
        monkeypatch.setenv(var, "")
    from httpx import ASGITransport, AsyncClient

    import app.db as db_mod2

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'u2.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db_mod2._engine = engine
    db_mod2._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    set_gateway_provider(InMemoryGatewayProvider())
    from tests.test_tasks import _seed

    async with db_mod2.get_session_factory()() as session:
        key, _ = await _seed(session)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            r = await ac.post("/api/v1/uploads", json={"filename": "a.mp4"},
                              headers={"X-API-Key": key})
        assert r.status_code == 503
        assert "not configured" in r.json()["detail"]
    finally:
        set_gateway_provider(InMemoryGatewayProvider())
        await db_mod2.reset_engine()


async def test_create_upload_contract(client):
    ac, key = client
    r = await ac.post("/api/v1/uploads", json={"filename": "meeting-room-3.mp4"},
                      headers={"X-API-Key": key})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["storage_uri"].startswith("s3://cap-bucket/cap-uploads/k")
    assert body["storage_uri"].endswith("/meeting-room-3.mp4")
    assert body["expires_in"] == 3600
    parsed = urlparse(body["upload_url"])
    qs = parse_qs(parsed.query)
    assert qs["X-Amz-Signature"][0] and len(qs["X-Amz-Signature"][0]) == 64
    assert parsed.hostname == "cap-bucket.oss-cn-hangzhou.aliyuncs.com"
    # object key namespace is per API key
    assert f"/k{body['object_key'].split('/k')[1].split('/')[0]}/" in body["object_key"]
    assert uuid.UUID(body["object_key"].split("/")[3])  # uuid segment parses


async def test_create_upload_rejects_bad_filename(client):
    ac, key = client
    r = await ac.post("/api/v1/uploads", json={"filename": "../etc/passwd"},
                      headers={"X-API-Key": key})
    assert r.status_code == 422
