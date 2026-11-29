"""Application settings loaded from environment (12-factor)."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAP_", env_file=".env", extra="ignore")

    # Storage
    database_url: str = "sqlite+aiosqlite:///./cap_platform.db"
    redis_url: str = "redis://localhost:6379/0"

    # API key encryption (Fernet key; required only when gateway sync stores plaintext)
    key_encryption_secret: str = ""

    # Service tokens for capability-side usage reporting (comma separated)
    usage_service_tokens: str = ""

    # Gateway provider selection: inmemory (local/tests) | apisix-crd (cluster)
    gateway_provider: str = "inmemory"
    # Namespace the rendered ApisixRoute/ApisixConsumer CRs land in (empty = omit)
    apisix_namespace: str = ""

    # Browser origins allowed to call the control-plane directly (comma separated).
    # Portal pages are client components fetching NEXT_PUBLIC_CONTROL_PLANE_URL.
    cors_origins: str = "http://localhost:8299,http://localhost:3000"

    # Loki URL for log-side reconciliation; empty = unconfigured (degrades)
    loki_url: str = ""

    # Admin gate: single admin account. Empty admin_password disables the
    # gate (dev/test). session_secret is the HMAC key for stateless tokens.
    admin_password: str = ""
    session_secret: str = ""

    # Login throttle: lock out after N consecutive failures
    login_max_attempts: int = 5
    login_lockout_seconds: int = 30

    # HMAC key for task callback webhook signatures (falls back to
    # session_secret when empty)
    callback_secret: str = ""

    # http_endpoint backend health probe interval (seconds)
    prober_interval_s: int = 30

    # Task defaults for the business /tasks protocol
    default_task_timeout_s: int = 3600
    default_task_max_attempts: int = 3

    # Jobs one control-plane replica may run at once (per-backend caps still
    # apply on top); long jobs each occupy one slot
    worker_max_inflight: int = 8

    # S3-compatible object store for presigned direct uploads (empty = the
    # upload API returns 503). Works with MinIO / Aliyun OSS / Tencent COS.
    object_store_endpoint: str = ""  # e.g. oss-cn-hangzhou.aliyuncs.com
    object_store_bucket: str = ""
    object_store_access_key: str = ""
    object_store_secret_key: str = ""
    object_store_region: str = "us-east-1"
    object_store_path_style: bool = False  # true for MinIO-style endpoint/bucket
    upload_url_ttl_s: int = 3600
    upload_prefix: str = "cap-uploads"

    @property
    def service_token_set(self) -> frozenset[str]:
        return frozenset(t.strip() for t in self.usage_service_tokens.split(",") if t.strip())


def get_settings() -> Settings:
    return Settings()
