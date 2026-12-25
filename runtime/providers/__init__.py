"""Model provider implementations (zero mandatory runtime dependencies)."""

from __future__ import annotations

from runtime.domain import ModelRequest, Provider

from .ollama import (
    EscalationAdapter,
    OllamaError,
    OllamaModel,
    validate_loopback_url,
)


class StaticModel:
    def __init__(self, provider: Provider):
        self.provider = provider

    def generate(self, request: ModelRequest) -> str:
        return f"{self.provider.name}:{request.payload}"


__all__ = [
    "EscalationAdapter",
    "OllamaError",
    "OllamaModel",
    "StaticModel",
    "validate_loopback_url",
]
