from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass


class AuthError(PermissionError):
    """Raised when bearer authentication fails at the loopback boundary (HTTP 401)."""


class RateLimitError(PermissionError):
    """Raised when the loopback sliding-window rate limit is exceeded (HTTP 429)."""

    def __init__(self, message: str = "rate limit exceeded", *, retry_after_seconds: int = 1):
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


@dataclass(frozen=True)
class EdgeConfig:
    bind_host: str = "127.0.0.1"
    bearer_token_sha256: str | None = None
    rate_limit_per_minute: int = 60


class LoopbackEdge:
    def __init__(
        self,
        config: EdgeConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config or EdgeConfig()
        if not self._is_loopback(self.config.bind_host):
            raise ValueError("public bind requires an external edge gateway; bind_host must be loopback")
        if self.config.rate_limit_per_minute < 1:
            raise ValueError("rate_limit_per_minute must be positive")
        self._clock = clock
        self._rate_lock = threading.Lock()
        self._request_times: deque[float] = deque()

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
        supplied = hashlib.sha256(authorization[7:].encode()).hexdigest()
        return hmac.compare_digest(supplied, self.config.bearer_token_sha256)

    def _check_rate_limit(self) -> None:
        now = self._clock()
        window_start = now - 60.0
        with self._rate_lock:
            while self._request_times and self._request_times[0] <= window_start:
                self._request_times.popleft()
            if len(self._request_times) >= self.config.rate_limit_per_minute:
                retry_after = math.ceil((self._request_times[0] + 60.0) - now)
                raise RateLimitError("rate limit exceeded", retry_after_seconds=retry_after)
            self._request_times.append(now)

    def guard(self, host: str, authorization: str | None) -> None:
        if not self._is_loopback(host):
            raise PermissionError("remote exposure is prohibited at the runtime loopback boundary")
        if not self.authorize(authorization):
            raise AuthError("missing or invalid bearer token")
        self._check_rate_limit()
