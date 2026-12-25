from __future__ import annotations

import hmac
import ipaddress
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class EdgeConfig:
    bind_host: str = "127.0.0.1"
    bearer_token_sha256: str | None = None
    rate_limit_per_minute: int = 60


class LoopbackEdge:
    def __init__(self, config: EdgeConfig | None = None):
        self.config = config or EdgeConfig()
        if not self._is_loopback(self.config.bind_host):
            raise ValueError("public bind requires an external edge gateway; bind_host must be loopback")

    @staticmethod
    def _is_loopback(host: str) -> bool:
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return host.lower() == "localhost"

    def authorize(self, authorization: str | None) -> bool:
        if self.config.bearer_token_sha256 is None:
            return False
        if not authorization or not authorization.startswith("Bearer "):
            return False
        import hashlib
        supplied = hashlib.sha256(authorization[7:].encode()).hexdigest()
        return hmac.compare_digest(supplied, self.config.bearer_token_sha256)

    def guard(self, host: str, authorization: str | None) -> None:
        if not self._is_loopback(host):
            raise PermissionError("remote exposure is prohibited at the runtime loopback boundary")
        if not self.authorize(authorization):
            raise PermissionError("missing or invalid bearer token")
