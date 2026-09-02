from __future__ import annotations

from dataclasses import dataclass

from .domain import ModelRequest, Provider, Workload
from .policy import RuntimePolicy


class RoutingError(RuntimeError):
    pass


@dataclass(frozen=True)
class RouteConfig:
    providers_by_workload: dict[Workload, tuple[Provider, ...]]


class ModelRouter:
    def __init__(self, config: RouteConfig, policy: RuntimePolicy):
        self.config = config
        self.policy = policy

    def resolve(self, request: ModelRequest) -> Provider:
        candidates = self.config.providers_by_workload.get(request.workload, ())
        if not candidates:
            raise RoutingError(f"no provider configured for {request.workload.value}")

        policy_rejected: list[str] = []
        for provider in candidates:
            try:
                self.policy.authorize_provider(provider)
            except PermissionError as exc:
                policy_rejected.append(str(exc))
                continue

            if provider.healthy:
                return provider

        if policy_rejected:
            raise RoutingError("; ".join(policy_rejected))
        raise RoutingError(f"no healthy provider for {request.workload.value}")
