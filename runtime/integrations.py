from __future__ import annotations


class BackendIntegration:
    """Boundary for third-party services.

    The core runtime depends on this interface rather than storing third-party
    credentials or implementing provider-specific OAuth flows.
    """

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    def call(self, service: str, operation: str, payload: dict) -> dict:
        self.calls.append((service, operation, payload))
        return {"service": service, "operation": operation, "accepted": True}
