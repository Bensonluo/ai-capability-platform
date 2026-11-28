"""S3-compatible presigned upload URLs (SigV4, no client SDK dependency).

Works with any S3-signature-v4-compatible store: MinIO, Aliyun OSS,
Tencent COS. The platform only signs PUT URLs — business clients upload
directly to object storage, so large videos never transit the platform.

The signer is validated against the AWS SigV4 presigned-URL test vector
(see tests/test_uploads.py); without that proof, hand-rolled crypto would
be recklessness, not simplicity.
"""

import hashlib
import hmac
import urllib.parse
from datetime import UTC, datetime

ALGORITHM = "AWS4-HMAC-SHA256"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


def _uri_encode(value: str, encode_slash: bool = True) -> str:
    safe = "-_.~" + ("/" if not encode_slash else "")
    return urllib.parse.quote(value, safe=safe)


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret: str, date: str, region: str, service: str) -> bytes:
    k_date = _hmac_sha256(f"AWS4{secret}".encode(), date)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def presign_s3_url(
    *,
    method: str,
    host: str,
    path: str,
    region: str,
    access_key: str,
    secret_key: str,
    expires_s: int,
    when: datetime | None = None,
) -> str:
    """SigV4 query-string auth for one object request (signed header: host).

    `path` starts with "/" and excludes the query string. Virtual-host style:
    host already contains the bucket (bucket.endpoint); for path-style
    stores put the bucket into `path` instead ("/bucket/key").
    """
    now = when or datetime.now(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = now.strftime("%Y%m%d")

    canonical_uri = "/".join(_uri_encode(seg) for seg in path.split("/") if seg)
    canonical_uri = "/" + canonical_uri
    params = {
        "X-Amz-Algorithm": ALGORITHM,
        "X-Amz-Credential": f"{access_key}/{date}/{region}/s3/aws4_request",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_s),
        "X-Amz-SignedHeaders": "host",
    }
    canonical_query = "&".join(
        f"{_uri_encode(k)}={_uri_encode(v)}"
        for k, v in sorted(params.items())
    )
    canonical_headers = f"host:{host}\n"
    canonical_request = "\n".join(  # noqa: FLY002 — the joined block mirrors the spec layout
        [method, canonical_uri, canonical_query, canonical_headers, "host", UNSIGNED_PAYLOAD]
    )

    scope = f"{date}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [ALGORITHM, amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()]
    )
    signature = hmac.new(
        _signing_key(secret_key, date, region, "s3"), string_to_sign.encode(), hashlib.sha256
    ).hexdigest()

    query = canonical_query + f"&X-Amz-Signature={signature}"
    return f"https://{host}{canonical_uri}?{query}"


def safe_filename(name: str, max_len: int = 100) -> str:
    """Restrict an upload filename to key-safe characters."""
    out = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    out = out.strip("._-") or "file"
    return out[:max_len]


def build_object_key(prefix: str, api_key_id: int, filename: str) -> str:
    """cap-uploads/k{key}/{yyyymmdd}/{uuid}/{filename} — per-key namespace."""
    import uuid

    day = datetime.now(UTC).strftime("%Y%m%d")
    return f"{prefix}/k{api_key_id}/{day}/{uuid.uuid4().hex}/{safe_filename(filename)}"


def presign_upload(
    *,
    endpoint: str,
    bucket: str,
    object_key: str,
    region: str,
    access_key: str,
    secret_key: str,
    ttl_s: int,
    path_style: bool = False,
    when: datetime | None = None,
) -> str:
    """Presigned PUT URL for one upload. Virtual-host style by default
    (bucket.endpoint — OSS/COS/MinIO standard); path_style flips to
    endpoint/bucket/key for stores that need it."""
    endpoint = endpoint.removeprefix("https://").removeprefix("http://").rstrip("/")
    if path_style:
        host = endpoint
        path = f"/{bucket}/{object_key}"
    else:
        host = f"{bucket}.{endpoint}"
        path = f"/{object_key}"
    return presign_s3_url(
        method="PUT",
        host=host,
        path=path,
        region=region,
        access_key=access_key,
        secret_key=secret_key,
        expires_s=ttl_s,
        when=when,
    )
