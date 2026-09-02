import pytest

from runtime.domain import ModelRequest, PrivacyMode, Provider, ProviderKind, Workload
from runtime.policy import PolicyViolation, RuntimePolicy
from runtime.routing import ModelRouter, RouteConfig, RoutingError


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
