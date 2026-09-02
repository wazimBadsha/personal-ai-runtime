from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol


class PrivacyMode(str, Enum):
    STANDARD = "standard"
    LOCAL_ONLY = "local_only"


class Workload(str, Enum):
    CHAT = "chat"
    REASONING = "reasoning"
    EMBEDDING = "embedding"
    VISION = "vision"


class ProviderKind(str, Enum):
    LOCAL = "local"
    BYOK = "byok"
    MANAGED = "managed"


@dataclass(frozen=True)
class ModelRequest:
    workload: Workload
    payload: str


@dataclass(frozen=True)
class Provider:
    name: str
    kind: ProviderKind
    healthy: bool = True


class ModelPort(Protocol):
    provider: Provider

    def generate(self, request: ModelRequest) -> str:
        ...


@dataclass(frozen=True)
class MemoryRecord:
    source: str
    content: str
    provenance: str
    record_id: str | None = None


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    required_scopes: frozenset[str] = frozenset()


@dataclass
class ExecutionContext:
    job_id: str
    scopes: set[str] = field(default_factory=set)


class ToolPort(Protocol):
    definition: ToolDefinition

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> Any:
        ...


class IntegrationPort(Protocol):
    def call(self, service: str, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        ...
