from dataclasses import dataclass

import pytest

from runtime.domain import ModelRequest, PrivacyMode, Provider, ProviderKind, Workload
from runtime.policy import PolicyViolation, RuntimePolicy
from runtime.routing import ModelRouter, RouteConfig, RoutingError


@dataclass
class _StubEgressResult:
    allowed: bool
    route: str
    reason: str
    payload: dict
    redactions: dict
    approval: str = "not_required"
    event: dict | None = None


class _StubEgressGate:
    def __init__(self, result: _StubEgressResult):
        self.result = result
        self.requests: list[dict] = []

    def route(self, request):
        self.requests.append(request)
        return self.result


def test_local_only_blocks_cloud_before_route_resolution():
    local = Provider("ollama", ProviderKind.LOCAL, healthy=False)
    cloud = Provider("managed", ProviderKind.MANAGED, healthy=True)
    router = ModelRouter(
        RouteConfig({Workload.CHAT: (local, cloud)}),
        RuntimePolicy(PrivacyMode.LOCAL_ONLY),
    )

    with pytest.raises(RoutingError):
        router.resolve(ModelRequest(Workload.CHAT, "hello"))


def test_standard_mode_uses_healthy_cloud_provider():
    cloud = Provider("managed", ProviderKind.MANAGED, healthy=True)
    router = ModelRouter(
        RouteConfig({Workload.CHAT: (cloud,)}),
        RuntimePolicy(),
    )
    assert router.resolve(ModelRequest(Workload.CHAT, "hello")).name == "managed"


def test_policy_rejects_non_local_provider():
    with pytest.raises(PolicyViolation):
        RuntimePolicy(PrivacyMode.LOCAL_ONLY).authorize_provider(
            Provider("cloud", ProviderKind.MANAGED)
        )


def test_resolve_with_egress_fails_closed_without_gate_for_cloud():
    cloud = Provider("managed", ProviderKind.MANAGED, healthy=True)
    router = ModelRouter(RouteConfig({Workload.CHAT: (cloud,)}), RuntimePolicy())

    with pytest.raises(RoutingError, match="egress_gate is required"):
        router.resolve_with_egress(ModelRequest(Workload.CHAT, "hello"), run_id="r-1")


def test_resolve_with_egress_denies_when_gate_blocks_or_routes_local():
    cloud = Provider("managed", ProviderKind.MANAGED, healthy=True)
    gate = _StubEgressGate(
        _StubEgressResult(allowed=False, route="blocked", reason="kill_switch_active", payload={}, redactions={})
    )
    router = ModelRouter(
        RouteConfig({Workload.CHAT: (cloud,)}, {"managed": "https://api.example.test/v1"}),
        RuntimePolicy(),
        egress_gate=gate,
        egress_request_factory=lambda **kw: kw,
    )

    with pytest.raises(RoutingError, match="kill_switch_active"):
        router.resolve_with_egress(ModelRequest(Workload.CHAT, "hello"), run_id="r-2", risk_score=90)


def test_resolve_with_egress_returns_redacted_payload_when_allowed():
    cloud = Provider("managed", ProviderKind.MANAGED, healthy=True)
    gate = _StubEgressGate(
        _StubEgressResult(
            allowed=True,
            route="outbound",
            reason="complexity_or_risk_threshold",
            payload={"task": "summarize", "context": "[REDACTED]"},
            redactions={"emails": 1},
            approval="approved",
        )
    )
    router = ModelRouter(
        RouteConfig({Workload.CHAT: (cloud,)}, {"managed": "https://api.example.test/v1"}),
        RuntimePolicy(),
        egress_gate=gate,
        egress_request_factory=lambda **kw: kw,
    )

    decision = router.resolve_with_egress(
        ModelRequest(Workload.CHAT, "summarize"),
        run_id="r-3",
        context="jane@example.com",
        risk_score=90,
        requires_human_approval=True,
    )
    assert decision.allowed
    assert decision.sanitized_payload == {"task": "summarize", "context": "[REDACTED]"}
    assert decision.redactions == {"emails": 1}
    assert decision.approval == "approved"
