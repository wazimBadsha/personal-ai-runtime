from __future__ import annotations

from dataclasses import dataclass

from .domain import PrivacyMode, Provider


class PolicyViolation(PermissionError):
    pass


@dataclass(frozen=True)
class RuntimePolicy:
    mode: PrivacyMode = PrivacyMode.STANDARD

    def authorize_provider(self, provider: Provider) -> None:
        if self.mode is PrivacyMode.LOCAL_ONLY and provider.kind.value != "local":
            raise PolicyViolation(
                f"provider '{provider.name}' is {provider.kind.value}; "
                "local_only mode permits local providers only"
            )
