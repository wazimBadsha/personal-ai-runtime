import pytest

from runtime.domain import ExecutionContext
from runtime.tools import EchoTool, ToolRegistry


def test_scoped_tool_executes():
    registry = ToolRegistry()
    registry.register(EchoTool())
    result = registry.execute(
        "echo",
        {"value": "hello"},
        ExecutionContext("job-1", {"tool:echo"}),
    )
    assert result == "hello"


def test_unscoped_tool_is_rejected():
    registry = ToolRegistry()
    registry.register(EchoTool())
    with pytest.raises(PermissionError):
        registry.execute("echo", {"value": "hello"}, ExecutionContext("job-1"))
