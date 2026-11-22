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

    @property
    def service_token_set(self) -> frozenset[str]:
        return frozenset(t.strip() for t in self.usage_service_tokens.split(",") if t.strip())


def get_settings() -> Settings:
    return Settings()
