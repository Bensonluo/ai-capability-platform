"""ApisixCRDProvider tests — CR shapes asserted against the official
ingress-controller v1.8 docs (verified 2026-11-20); no cluster needed."""

import pytest

from app.gateway.providers.apisix_crd import (
    ApisixCRDProvider,
    _consumer_plugins,
    dns_name,
    render_consumer,
    render_route,
)
from app.gateway.providers.base import GatewayProvider, RouteSpec


def _spec(**kw) -> RouteSpec:
    defaults = {"slug": "cv-order", "upstream_service": "cv-order-svc", "upstream_port": 3000}
    defaults.update(kw)
    return RouteSpec(**defaults)


def test_dns_name_sanitizes_and_validates():
    assert dns_name("cap_ab12") == "cap-ab12"
    with pytest.raises(ValueError):
        dns_name("Bad/Name")


def test_route_spec_quota_defaults():
    spec = _spec()
    assert spec.quota_rpm is None and spec.quota_concurrency is None
    assert spec.canary_weight == 100


def test_render_consumer_keyauth():
    cr = render_consumer("cap_ab12", "cap_secret123")
    assert cr["apiVersion"] == "apisix.apache.org/v2"
    assert cr["kind"] == "ApisixConsumer"
    assert cr["metadata"]["name"] == "cap-ab12"  # '_' illegal in K8s names
    # exact doc path: spec.authParameter.keyAuth.value.key
    assert cr["spec"]["authParameter"]["keyAuth"]["value"]["key"] == "cap_secret123"
    # no quota → no plugins field at all (CRD optional)
    assert "plugins" not in cr["spec"]


def test_render_consumer_with_quota_plugins():
    cr = render_consumer("cap_ab12", "cap_secret123", plugins=_consumer_plugins(5, 2))
    plugins = cr["spec"]["plugins"]
    assert plugins[0]["name"] == "limit-count"
    assert plugins[0]["config"]["count"] == 5
    assert plugins[0]["config"]["time_window"] == 60
    assert plugins[0]["config"]["key"] == "consumer_name"
    assert plugins[1]["name"] == "limit-conn"
    assert plugins[1]["config"]["conn"] == 2
    assert plugins[1]["config"]["default_conn_delay"] == 0.1  # required by 3.21


def test_consumer_plugins_none_when_no_quota():
    assert _consumer_plugins(None, None) == []
    assert _consumer_plugins(60, None)[0]["name"] == "limit-count"
    assert len(_consumer_plugins(None, 8)) == 1  # concurrency limit only


def test_render_route_basic_shape():
    cr = render_route(_spec(), namespace="cap-platform")
    rule = cr["spec"]["http"][0]
    assert cr["kind"] == "ApisixRoute"
    assert cr["metadata"]["namespace"] == "cap-platform"
    assert rule["match"]["paths"] == ["/api/cv-order/*"]
    assert rule["backends"][0]["serviceName"] == "cv-order-svc"
    assert rule["backends"][0]["servicePort"] == 3000
    assert rule["backends"][0]["weight"] == 100
    assert rule["authentication"] == {"enable": True, "type": "keyAuth"}
    # always-on: prefix strip + consumer attribution header
    assert rule["plugins"][0]["name"] == "proxy-rewrite"
    assert rule["plugins"][0]["config"]["regex_uri"] == ["^/api/cv-order/(.*)", "/$1"]
    assert rule["plugins"][0]["config"]["headers"]["set"] == {
        "X-Consumer-Name": "$consumer_name"
    }


def test_render_route_without_quota_has_no_limit_plugins():
    cr = render_route(_spec())
    names = [p["name"] for p in cr["spec"]["http"][0]["plugins"]]
    assert "limit-count" not in names and "limit-conn" not in names


def test_render_route_with_quota():
    cr = render_route(_spec(quota_rpm=120, quota_concurrency=8))
    plugins = {p["name"]: p["config"] for p in cr["spec"]["http"][0]["plugins"]}
    lc = plugins["limit-count"]
    assert lc["count"] == 120 and lc["time_window"] == 60
    assert lc["key"] == "consumer_name" and lc["rejected_code"] == 429
    assert plugins["limit-conn"]["conn"] == 8 and plugins["limit-conn"]["burst"] == 0
    assert plugins["limit-conn"]["default_conn_delay"] == 0.1  # required by 3.21


def test_render_route_canary_weight_maps_to_backend_weight():
    cr = render_route(_spec(canary_weight=10))
    assert cr["spec"]["http"][0]["backends"][0]["weight"] == 10


def test_provider_satisfies_protocol_and_collects_crs():
    provider = ApisixCRDProvider()
    assert isinstance(provider, GatewayProvider)  # runtime_checkable protocol

    provider.sync_key("cap_secret123", "cap_ab12")
    action, cr = provider.applied[-1]
    assert action == "apply" and cr["kind"] == "ApisixConsumer"
    assert cr["metadata"]["name"] == "cap-ab12"

    provider.revoke_key("cap_ab12")
    action, cr = provider.applied[-1]
    assert action == "delete" and cr["kind"] == "ApisixConsumer"
    assert cr["metadata"]["name"] == "cap-ab12"


def test_provider_upsert_route_and_status():
    provider = ApisixCRDProvider()
    provider.upsert_route(capability=None, spec=_spec())  # type: ignore[arg-type]
    status = provider.get_route_status("cv-order")
    assert status.ready and "applied" in status.detail
    assert not provider.get_route_status("unknown").ready


def test_injected_apply_fn_is_used():
    calls: list[tuple[str, str]] = []

    def apply_fn(action: str, cr: dict) -> None:
        calls.append((action, cr["kind"]))

    provider = ApisixCRDProvider(apply_fn=apply_fn)
    provider.sync_key("cap_x", "cap_ab12")
    assert calls == [("apply", "ApisixConsumer")]


def test_build_provider_from_settings(monkeypatch):
    from app.config import Settings
    from app.gateway.providers.apisix_crd import build_provider
    from app.gateway.providers.base import InMemoryGatewayProvider

    # default: inmemory
    p = build_provider(Settings(gateway_provider="inmemory"))
    assert isinstance(p, InMemoryGatewayProvider)

    # apisix-crd without kubernetes lib -> render collector (no crash)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    p2 = build_provider(
        Settings(gateway_provider="apisix-crd", apisix_namespace="cap-platform")
    )
    assert isinstance(p2, ApisixCRDProvider)
    p2.sync_key("cap_secret", "cap_ab12")
    assert p2.applied[-1][1]["kind"] == "ApisixConsumer"
    assert p2.applied[-1][1]["metadata"]["namespace"] == "cap-platform"
    # delete requires namespace: without it the dynamic client raises ValueError
    p2.revoke_key("cap_ab12")
    assert p2.applied[-1][1]["metadata"]["namespace"] == "cap-platform"
