from __future__ import annotations

from .domain import ModelRequest, Provider


class StaticModel:
    def __init__(self, provider: Provider):
        self.provider = provider

    def generate(self, request: ModelRequest) -> str:
        return f"{self.provider.name}:{request.payload}"
