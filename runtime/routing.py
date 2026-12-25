from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from .domain import ModelRequest, Provider, ProviderKind, Workload
from .policy import RuntimePolicy


class RoutingError(RuntimeError):
    pass


class EgressGatePort(Protocol):
    def route(self, request: Any) -> Any:
        ...


@dataclass(frozen=True)
class RouteConfig:
    providers_by_workload: dict[Workload, tuple[Provider, ...]]
    endpoints_by_provider: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RoutingDecision:
    provider: Provider
    route: str
    allowed: bool
    reason: str
    sanitized_payload: dict[str, Any] = field(default_factory=dict)
    redactions: dict[str, int] = field(default_factory=dict)
    approval: str = "not_required"
    event: dict[str, Any] | None = None


def _default_egress_request(**kwargs: Any) -> Any:
    egress_mod = importlib.import_module("ai_fabric.egress")
    return egress_mod.EgressRequest(**kwargs)


class ModelRouter:
    def __init__(
        self,
        config: RouteConfig,
        policy: RuntimePolicy,
        *,
        egress_gate: EgressGatePort | None = None,
        egress_request_factory: Callable[..., Any] | None = None,
    ):
        self.config = config
        self.policy = policy
        self.egress_gate = egress_gate
        self._egress_request_factory = egress_request_factory or _default_egress_request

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

    def resolve_with_egress(
        self,
        request: ModelRequest,
        *,
        run_id: str,
        context: str = "",
        extra_payload: Mapping[str, Any] | None = None,
        risk_score: float = 0.0,
        complexity: float = 0.0,
        task_type: str = "general",
        scope: str | None = None,
        force_escalation: bool = False,
        requires_human_approval: bool = False,
    ) -> RoutingDecision:
        provider = self.resolve(request)
        if provider.kind is ProviderKind.LOCAL:
            return RoutingDecision(
                provider=provider,
                route="local",
                allowed=True,
                reason="local_provider",
                sanitized_payload={"task": request.payload, "context": context},
            )

        if self.egress_gate is None:
            raise RoutingError(
                f"provider '{provider.name}' is non-local; egress_gate is required (fail-closed)"
            )

        endpoint = self.config.endpoints_by_provider.get(provider.name)
        egress_request = self._egress_request_factory(
            run_id=run_id,
            task=request.payload,
            context=context,
            payload=dict(extra_payload or {}),
            risk_score=risk_score,
            complexity=complexity,
            task_type=task_type,
            provider=provider.name,
            endpoint=endpoint,
            force_escalation=force_escalation,
            requires_human_approval=requires_human_approval,
            scope=scope,
        )
        result = self.egress_gate.route(egress_request)
        if not result.allowed or result.route != "outbound":
            raise RoutingError(f"egress denied for '{provider.name}': {result.reason}")

        return RoutingDecision(
            provider=provider,
            route=result.route,
            allowed=True,
            reason=result.reason,
            sanitized_payload=dict(result.payload),
            redactions=dict(result.redactions),
            approval=result.approval,
            event=dict(result.event) if result.event is not None else None,
        )
