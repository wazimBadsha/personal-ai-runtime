"""Scoped, allowlisted MCP gateway over the runtime ToolRegistry."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .domain import ExecutionContext, ToolPort
from .tools import ToolRegistry

AuditSink = Callable[[str, dict[str, Any], str], Any]
ApprovalHook = Callable[[Mapping[str, Any]], bool]


@dataclass(frozen=True)
class MCPServerEntry:
    server_id: str
    name: str
    transport: str
    endpoint_hash: str
    trust_tier: str = "restricted"
    enabled: bool = True


@dataclass(frozen=True)
class MCPToolEntry:
    tool_name: str
    server_id: str
    required_scopes: frozenset[str] = field(default_factory=frozenset)
    side_effect_level: str = "read"
    approval_required: bool = False


class MCPGateway:
    """Enforces server allowlist, tool scopes, approvals, and content-free audit logging."""

    def __init__(
        self,
        registry: ToolRegistry | None = None,
        *,
        approval_hook: ApprovalHook | None = None,
        audit_sink: AuditSink | None = None,
        capture_raw: bool = False,
        producer: str = "mcp",
    ) -> None:
        self.registry = registry or ToolRegistry()
        self.approval_hook = approval_hook
        self.audit_sink = audit_sink
        self.capture_raw = capture_raw
        self.producer = producer
        self._servers: dict[str, MCPServerEntry] = {}
        self._tools: dict[str, MCPToolEntry] = {}

    @staticmethod
    def hash_endpoint(endpoint: str) -> str:
        return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()

    def register_server(self, entry: MCPServerEntry) -> None:
        if entry.server_id in self._servers:
            raise ValueError(f"MCP server already registered: {entry.server_id}")
        self._servers[entry.server_id] = entry

    def register_tool(self, metadata: MCPToolEntry, tool: ToolPort) -> None:
        if metadata.server_id not in self._servers:
            raise ValueError(f"unknown MCP server: {metadata.server_id}")
        if metadata.tool_name != tool.definition.name:
            raise ValueError(
                f"MCP tool metadata name '{metadata.tool_name}' does not match "
                f"tool definition '{tool.definition.name}'"
            )
        self.registry.register(tool)
        self._tools[metadata.tool_name] = metadata

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.audit_sink is not None:
            self.audit_sink(event_type, payload, self.producer)

    def _summarize(self, value: Any) -> Any:
        if self.capture_raw:
            return value
        if isinstance(value, Mapping):
            return {"redacted": True, "keys": sorted(str(k) for k in value)}
        if isinstance(value, (list, tuple)):
            return {"redacted": True, "count": len(value)}
        return {"redacted": True, "type": type(value).__name__}

    def invoke(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context: ExecutionContext,
    ) -> Any:
        meta = self._tools.get(tool_name)
        if meta is None:
            raise PermissionError(f"MCP tool is not allowlisted: {tool_name}")

        server = self._servers.get(meta.server_id)
        if server is None or not server.enabled:
            raise PermissionError(f"MCP server is disabled or missing: {meta.server_id}")

        required = meta.required_scopes
        missing = required - context.scopes
        if missing:
            raise PermissionError(
                f"MCP tool '{tool_name}' requires scopes: {', '.join(sorted(missing))}"
            )

        if meta.approval_required:
            if self.approval_hook is None:
                self._emit(
                    "approval.denied",
                    {"protocol": "mcp", "server_id": server.server_id, "tool": tool_name, "outcome": "denied_no_hook"},
                )
                raise PermissionError(f"MCP tool '{tool_name}' requires approval hook")
            approved = bool(
                self.approval_hook(
                    {
                        "server_id": server.server_id,
                        "tool": tool_name,
                        "trust_tier": server.trust_tier,
                        "side_effect_level": meta.side_effect_level,
                    }
                )
            )
            self._emit(
                "approval.granted" if approved else "approval.denied",
                {
                    "protocol": "mcp",
                    "server_id": server.server_id,
                    "tool": tool_name,
                    "outcome": "approved" if approved else "denied",
                },
            )
            if not approved:
                raise PermissionError(f"MCP tool '{tool_name}' approval denied")

        self._emit(
            "tool.requested",
            {
                "protocol": "mcp",
                "server_id": server.server_id,
                "tool": tool_name,
                "arguments": self._summarize(arguments),
            },
        )
        try:
            result = self.registry.execute(tool_name, arguments, context)
        except Exception as exc:
            self._emit(
                "tool.response",
                {
                    "protocol": "mcp",
                    "server_id": server.server_id,
                    "tool": tool_name,
                    "error": type(exc).__name__,
                },
            )
            raise
        self._emit(
            "tool.response",
            {
                "protocol": "mcp",
                "server_id": server.server_id,
                "tool": tool_name,
                "result": self._summarize(result),
            },
        )
        return result
