"""Gateway provider abstraction (§3.4) — the control plane never talks to a specific
gateway directly; it goes through this protocol so APISIX can be swapped later.

Two implementations planned:
- ApisixCRDProvider (V1): renders ApisixRoute / ApisixConsumer CRs
- CompanyGatewayProvider: future adapter for a company-managed gateway
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.models.capability import Capability


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """Declarative description of one capability route (gateway-agnostic)."""

    slug: str
    upstream_service: str  # K8s Service name, e.g. "cv-order-recognizer"
    upstream_port: int
    canary_weight: int = 100  # 100 = all traffic to this version
    # Gateway-side quota (subscription defaults; None = no gateway limit plugin)
    quota_rpm: int | None = None
    quota_concurrency: int | None = None
    # Upstream timeouts (seconds). Long CV/video inference needs a generous
    # read timeout — gateway defaults (60s) would 504 mid-inference.
    timeout_connect_s: int = 5
    timeout_read_s: int = 300
    timeout_send_s: int = 300
    # Upstream retry attempts on connection errors (not on app errors)
    retries: int = 1


@dataclass(frozen=True, slots=True)
class RouteStatus:
    slug: str
    ready: bool
    detail: str = ""


@runtime_checkable
class GatewayProvider(Protocol):
    def sync_key(
        self,
        key_plaintext: str,
        key_prefix: str,
        quota_rpm: int | None = None,
        quota_concurrency: int | None = None,
    ) -> None:
        """Create or update the gateway credential for an API key.

        quota_* are the key's effective limits - providers
        translate them into their own rate-limit mechanism; None = unlimited.
        """
        ...

    def revoke_key(self, key_prefix: str) -> None:
        """Remove the gateway credential; must take effect within seconds."""
        ...

    def upsert_route(self, capability: Capability, spec: RouteSpec) -> None:
        """Create or update routing for a capability (incl. canary weight)."""
        ...

    def get_route_status(self, slug: str) -> RouteStatus:
        """Read back route state for ops view (`GET /ops/gateway/status`)."""
        ...


class InMemoryGatewayProvider:
    """No-op provider used in tests and local dev without a cluster."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}
        self.quotas: dict[str, tuple[int | None, int | None]] = {}
        self.routes: dict[str, RouteSpec] = {}
        self.revoked: list[str] = []

    def sync_key(
        self,
        key_plaintext: str,
        key_prefix: str,
        quota_rpm: int | None = None,
        quota_concurrency: int | None = None,
    ) -> None:
        self.keys[key_prefix] = key_plaintext
        self.quotas[key_prefix] = (quota_rpm, quota_concurrency)

    def revoke_key(self, key_prefix: str) -> None:
        self.keys.pop(key_prefix, None)
        self.revoked.append(key_prefix)

    def upsert_route(self, capability: Capability, spec: RouteSpec) -> None:
        self.routes[spec.slug] = spec

    def get_route_status(self, slug: str) -> RouteStatus:
        if slug in self.routes:
            return RouteStatus(slug=slug, ready=True)
        return RouteStatus(slug=slug, ready=False, detail="route not found")
