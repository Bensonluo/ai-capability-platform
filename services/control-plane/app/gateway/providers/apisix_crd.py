"""APISIX ingress-controller (AIC) provider: translates platform objects
into ApisixRoute / ApisixConsumer CRs.

Verified against AIC 2.x + APISIX 3.21 on k3d (2026-11-21): CRs must carry
spec.ingressClassName (silently ignored otherwise); limit-count / limit-conn
/ proxy-rewrite shapes validated end-to-end.
"""


import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.gateway.providers.base import (
    GatewayProvider,
    InMemoryGatewayProvider,
    RouteSpec,
    RouteStatus,
)
from app.models.capability import Capability

if TYPE_CHECKING:  # kubernetes is an optional extra ([project.optional-dependencies] k8s)
    from app.config import Settings

logger = logging.getLogger(__name__)

# CRs without spec.ingressClassName are silently ignored by AIC 2.x;
# the chart default IngressClass name is "apisix".
INGRESS_CLASS = "apisix"

# action ("apply" | "delete") + the CR dict (delete carries only kind/name)
CRApplyFn = Callable[[str, dict], None]

# DNS-1123 label: lowercase alphanumeric plus '-', must start/end alphanumeric, ≤63 chars
_DNS_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def dns_name(raw: str) -> str:
    """K8s object names reject '_'; keys and slugs use '_' freely. Convert and validate.

    Collisions after `_`→`-` (e.g. cap_ab-c vs cap_a.b) are theoretically possible
    but need a ~2^-30 prefix pattern; accepted for V1.
    """
    name = raw.lower().replace("_", "-")
    if not _DNS_LABEL.match(name):
        raise ValueError(f"{raw!r} cannot be mapped to a DNS-1123 object name")
    return name


def _consumer_plugins(quota_rpm: int | None, quota_concurrency: int | None) -> list[dict]:
    """Consumer-level plugins for per-key rate/concurrency limits.

    Route-level limit-count cannot vary per consumer; consumer-level
    plugins can. count with the default 60s window = RPM semantics.
    policy=local suffices for a single gateway replica; redis for more.
    """
    plugins = []
    if quota_rpm is not None:
        plugins.append(
            {
                "name": "limit-count",
                "enable": True,
                "config": {
                    "count": quota_rpm,
                    "time_window": 60,
                    "key": "consumer_name",
                    "rejected_code": 429,
                },
            }
        )
    if quota_concurrency is not None:
        plugins.append(
            {
                "name": "limit-conn",
                "enable": True,
                "config": {
                    "conn": quota_concurrency,
                    "burst": 0,
                    # required >0 by APISIX 3.21 (otherwise the whole consumer PUT is 400);
                    # with burst=0 the value does not affect the verdict, schema only.
                    "default_conn_delay": 0.1,
                    "key": "consumer_name",
                    "rejected_code": 429,
                },
            }
        )
    return plugins


def render_consumer(
    key_prefix: str,
    key_plaintext: str,
    namespace: str | None = None,
    plugins: list[dict] | None = None,
) -> dict:
    """ApisixConsumer CR for one platform API key (key-auth credential).

    plugins: consumer-level plugin list (e.g. limit-count), usually built by
    _consumer_plugins from the key's workspace subscription quotas.
    """
    metadata: dict = {
        "name": dns_name(key_prefix),
        "labels": {"app.kubernetes.io/managed-by": "cap-control-plane"},
    }
    if namespace:
        metadata["namespace"] = namespace
    spec: dict = {
        "ingressClassName": INGRESS_CLASS,
        "authParameter": {
            "keyAuth": {"value": {"key": key_plaintext}},
        },
    }
    if plugins:
        spec["plugins"] = plugins
    return {
        "apiVersion": "apisix.apache.org/v2",
        "kind": "ApisixConsumer",
        "metadata": metadata,
        "spec": spec,
    }


def _route_plugins(spec: RouteSpec) -> list[dict]:
    """Gateway plugins for one capability route, verified shapes first."""
    plugins = [
        # $consumer_name (filled after auth) is forwarded upstream for
        # per-key usage attribution by the capability reporter.
        {
            "name": "proxy-rewrite",
            "enable": True,
            "config": {
                "regex_uri": [f"^/api/{spec.slug}/(.*)", "/$1"],
                "headers": {"set": {"X-Consumer-Name": "$consumer_name"}},
            },
        },
    ]
    if spec.quota_rpm is not None:
        # limit-count shape verified in ingress-controller docs example.
        # key=consumer_name → count per API key (auth plugins run before limit-count).
        plugins.append(
            {
                "name": "limit-count",
                "enable": True,
                "config": {
                    "count": spec.quota_rpm,
                    "time_window": 60,
                    "key": "consumer_name",
                    "rejected_code": 429,
                },
            }
        )
    if spec.quota_concurrency is not None:
        plugins.append(
            {
                "name": "limit-conn",
                "enable": True,
                "config": {
                    "conn": spec.quota_concurrency,
                    "burst": 0,
                    "default_conn_delay": 0.1,  # required by 3.21
                    "key": "consumer_name",
                    "rejected_code": 429,
                },
            }
        )
    return plugins


def render_route(spec: RouteSpec, namespace: str | None = None) -> dict:
    """ApisixRoute CR for one capability. Platform contract: `/api/<slug>/*`.

    canary_weight maps to backends[].weight (built-in traffic-split); V1
    renders a single backend — a two-backend canary is a future extension.
    """
    metadata: dict = {
        "name": dns_name(spec.slug),
        "labels": {"app.kubernetes.io/managed-by": "cap-control-plane"},
    }
    if namespace:
        metadata["namespace"] = namespace
    return {
        "apiVersion": "apisix.apache.org/v2",
        "kind": "ApisixRoute",
        "metadata": metadata,
        "spec": {
            "ingressClassName": INGRESS_CLASS,
            "http": [
                {
                    "name": f"{dns_name(spec.slug)}-predict",
                    "match": {"paths": [f"/api/{spec.slug}/*"]},
                    "backends": [
                        {
                            "serviceName": dns_name(spec.upstream_service),
                            "servicePort": spec.upstream_port,
                            "weight": spec.canary_weight,
                        }
                    ],
                    # Long-payload upstreams (video/CV inference) need
                    # timeouts above gateway defaults; retries cover
                    # transient connection errors only.
                    "timeout": {
                        "connect": spec.timeout_connect_s,
                        "read": spec.timeout_read_s,
                        "send": spec.timeout_send_s,
                    },
                    "retries": spec.retries,
                    "authentication": {"enable": True, "type": "keyAuth"},
                    "plugins": _route_plugins(spec),
                }
            ]
        },
    }


class ApisixCRDProvider:
    """GatewayProvider over APISIX ingress-controller CRDs.

    apply_fn is injected by deployment (kubectl apply / kubernetes-client);
    when omitted, CRs are only logged — safe for local dev and tests.
    get_route_status reads the last-applied in-memory view; cluster mode
    should extend it to read the CR back from the API server.
    """

    def __init__(self, apply_fn: CRApplyFn | None = None, namespace: str | None = None) -> None:
        self._namespace = namespace
        self._routes: dict[str, RouteSpec] = {}
        self._keys: set[str] = set()
        if apply_fn is None:
            self.applied: list[tuple[str, dict]] = []

            def collector(action: str, cr: dict) -> None:
                self.applied.append((action, cr))
                logger.debug(" apisix-crd %s %s", action, cr.get("kind"))

            self._apply = collector
        else:
            self.applied = []
            self._apply = apply_fn

    def sync_key(
        self,
        key_plaintext: str,
        key_prefix: str,
        quota_rpm: int | None = None,
        quota_concurrency: int | None = None,
    ) -> None:
        self._apply(
            "apply",
            render_consumer(
                key_prefix,
                key_plaintext,
                namespace=self._namespace,
                plugins=_consumer_plugins(quota_rpm, quota_concurrency),
            ),
        )
        self._keys.add(key_prefix)

    def revoke_key(self, key_prefix: str) -> None:
        # Delete requires namespace (or a selector) on the dynamic client;
        # without it the call raises ValueError and the request 500s.
        meta: dict = {"name": dns_name(key_prefix)}
        if self._namespace:
            meta["namespace"] = self._namespace
        self._apply(
            "delete",
            {
                "apiVersion": "apisix.apache.org/v2",
                "kind": "ApisixConsumer",
                "metadata": meta,
            },
        )
        self._keys.discard(key_prefix)

    def upsert_route(self, capability: Capability, spec: RouteSpec) -> None:
        self._apply("apply", render_route(spec, namespace=self._namespace))
        self._routes[spec.slug] = spec

    def get_route_status(self, slug: str) -> RouteStatus:
        if slug in self._routes:
            return RouteStatus(slug=slug, ready=True, detail="CR applied")
        return RouteStatus(slug=slug, ready=False, detail="no CR applied by this control plane")


def _k8s_apply_fn() -> CRApplyFn | None:
    """Real cluster applier via the kubernetes python client (optional extra).

    Uses the dynamic client so CRDs need no generated models. Returns None
    when the lib is absent — caller falls back to the log-only collector.
    """
    try:
        from kubernetes import config as k8s_config
        from kubernetes.client import ApiClient

        # kubernetes.dynamic is the recommended path on kubernetes>=28
        try:
            from kubernetes.dynamic import DynamicClient
        except ImportError:
            from kubernetes.client.api.dynamic_client import DynamicClient
    except ImportError:
        logger.warning("kubernetes lib not installed — APISIX CRs render-only (install extra: .[k8s])")
        return None

    try:
        k8s_config.load_incluster_config()
    except Exception:  # noqa: BLE001 — dev outside cluster
        try:
            k8s_config.load_kube_config()
        except Exception:  # noqa: BLE001 — no kubeconfig either
            logger.warning("no K8s config available — APISIX CRs render-only")
            return None

    client = DynamicClient(ApiClient())
    resources = {
        "ApisixRoute": client.resources.get(api_version="apisix.apache.org/v2", kind="ApisixRoute"),
        "ApisixConsumer": client.resources.get(
            api_version="apisix.apache.org/v2", kind="ApisixConsumer"
        ),
    }

    def apply(action: str, cr: dict) -> None:
        res = resources[cr["kind"]]
        if action == "delete":
            res.delete(name=cr["metadata"]["name"], namespace=cr["metadata"].get("namespace"))
            return
        body = dict(cr)
        body.setdefault("metadata", {})["labels"] = {
            **body["metadata"].get("labels", {}),
            "app.kubernetes.io/managed-by": "cap-control-plane",
        }
        # create-or-replace: PUT without resourceVersion returns 422; on
        # conflict GET the current resourceVersion and replace.
        name = body["metadata"]["name"]
        namespace = body["metadata"].get("namespace")
        try:
            res.create(body=body)
        except Exception:  # noqa: BLE001 — already exists → GET rv → replace
            try:
                existing = res.get(name=name, namespace=namespace)
                body["metadata"]["resourceVersion"] = existing.metadata.resourceVersion
            except Exception:  # noqa: BLE001 - on GET failure, replace bare
                logger.debug("get before replace failed for %s — replacing bare", name)
            res.replace(body=body, name=name, namespace=namespace)

    return apply


def build_provider(settings: "Settings") -> "GatewayProvider":
    """Settings-driven factory: CAP_GATEWAY_PROVIDER=inmemory | apisix-crd."""
    if settings.gateway_provider == "apisix-crd":
        return ApisixCRDProvider(
            apply_fn=_k8s_apply_fn(),  # None -> built-in collector
            namespace=settings.apisix_namespace or None,
        )
    return InMemoryGatewayProvider()
