from __future__ import annotations

from typing import Any

from .domain import ExecutionContext, ToolDefinition, ToolPort


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolPort] = {}

    def register(self, tool: ToolPort) -> None:
        if tool.definition.name in self._tools:
            raise ValueError(f"tool already registered: {tool.definition.name}")
        self._tools[tool.definition.name] = tool

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        context: ExecutionContext,
    ) -> Any:
        try:
            tool = self._tools[name]
        except KeyError as exc:
            raise KeyError(f"unknown tool: {name}") from exc

        missing = tool.definition.required_scopes - context.scopes
        if missing:
            raise PermissionError(
                f"tool '{name}' requires scopes: {', '.join(sorted(missing))}"
            )

        return tool.execute(arguments, context)


class EchoTool:
    definition = ToolDefinition("echo", frozenset({"tool:echo"}))

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> str:
        return str(arguments.get("value", ""))
