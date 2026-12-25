from __future__ import annotations

import hashlib
import http.client
import json
import threading
from pathlib import Path

import pytest

from runtime.config import load_daemon_config
from runtime.domain import ExecutionContext
from runtime.edge import EdgeConfig, LoopbackEdge
from runtime.mcp_gateway import MCPGateway, MCPServerEntry, MCPToolEntry
from runtime.server import MAX_REQUEST_BODY_BYTES, DaemonServices, create_server
from runtime.tools import EchoTool
from runtime.workflows import WorkflowState, WorkflowStore


def _http_call(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def test_load_daemon_config_validates_loopback_and_token(tmp_path: Path) -> None:
    cfg_file = tmp_path / "edge.toml"
    cfg_file.write_text(
        'bind_host = "127.0.0.1"\nbind_port = 8123\nrate_limit_per_minute = 30\n'
        'bearer_token_env = "TEST_EDGE_TOKEN"\n\n[public_exposure]\nenabled = false\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing required bearer token"):
        load_daemon_config(cfg_file, env={})

    cfg = load_daemon_config(cfg_file, env={"TEST_EDGE_TOKEN": "s3cr3t"})
    assert cfg.bind_host == "127.0.0.1"
    assert cfg.bind_port == 8123
    assert cfg.edge.bearer_token_sha256 == hashlib.sha256(b"s3cr3t").hexdigest()

    public_cfg = tmp_path / "public.toml"
    public_cfg.write_text(
        'bind_host = "127.0.0.1"\n[public_exposure]\nenabled = true\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="public_exposure"):
        load_daemon_config(public_cfg, env={"TEST_EDGE_TOKEN": "s3cr3t", "PERSONAL_AI_RUNTIME_EDGE_TOKEN": "s3cr3t"})


def test_mcp_gateway_enforces_allowlist_scopes_approval_and_redaction() -> None:
    audit_events: list[tuple[str, dict, str]] = []
    gateway = MCPGateway(
        approval_hook=lambda details: details["tool"] == "echo",
        audit_sink=lambda et, payload, prod: audit_events.append((et, payload, prod)),
        capture_raw=False,
    )
    server = MCPServerEntry(
        server_id="local-mcp",
        name="Local Tools",
        transport="stdio",
        endpoint_hash=MCPGateway.hash_endpoint("stdio://local"),
    )
    gateway.register_server(server)
    gateway.register_tool(
        MCPToolEntry(
            tool_name="echo",
            server_id="local-mcp",
            required_scopes=frozenset({"tool:echo"}),
            approval_required=True,
        ),
        EchoTool(),
    )

    with pytest.raises(PermissionError, match="not allowlisted"):
        gateway.invoke("unknown", {}, ExecutionContext("j1", {"tool:echo"}))
    with pytest.raises(PermissionError, match="requires scopes"):
        gateway.invoke("echo", {"value": "hi"}, ExecutionContext("j2", set()))

    result = gateway.invoke("echo", {"value": "sensitive-secret"}, ExecutionContext("j3", {"tool:echo"}))
    assert result == "sensitive-secret"
    assert "sensitive-secret" not in json.dumps(audit_events)
    assert [e[0] for e in audit_events] == ["approval.granted", "tool.requested", "tool.response"]


def test_http_edge_boundaries_401_429_and_413(tmp_path: Path) -> None:
    token = "boundary-token"
    edge = LoopbackEdge(
        EdgeConfig(
            bearer_token_sha256=hashlib.sha256(token.encode()).hexdigest(),
            rate_limit_per_minute=2,
        )
    )
    server = create_server("127.0.0.1", 0, DaemonServices(edge=edge))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 401 on missing and invalid bearer token
        status, headers, _ = _http_call(port, "GET", "/health")
        assert status == 401
        assert headers.get("www-authenticate") == "Bearer"

        status, _, _ = _http_call(port, "GET", "/health", headers={"Authorization": "Bearer wrong"})
        assert status == 401

        auth = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        # 413 on payload > 1 MiB (consumes 1st allowed request)
        oversized = b'{"x":"' + (b"a" * MAX_REQUEST_BODY_BYTES) + b'"}'
        assert len(oversized) > MAX_REQUEST_BODY_BYTES
        status, _, _ = _http_call(port, "POST", "/v1/route", headers=auth, body=oversized)
        assert status == 413

        # 200 on 2nd allowed request
        status, _, raw = _http_call(port, "GET", "/health", headers=auth)
        assert status == 200
        assert json.loads(raw)["ok"] is True

        # 429 + Retry-After on 3rd request inside 60s window
        status, headers, _ = _http_call(port, "GET", "/health", headers=auth)
        assert status == 429
        assert int(headers["retry-after"]) >= 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_workflow_store_transitions_and_closes_cleanly(tmp_path: Path) -> None:
    store = WorkflowStore(tmp_path / "workflows.db")
    wf = store.create("wf-1")
    assert wf.state is WorkflowState.PENDING
    wf = store.transition("wf-1", WorkflowState.RUNNING)
    assert wf.attempts == 1
    wf = store.transition("wf-1", WorkflowState.SUCCEEDED)
    assert wf.state is WorkflowState.SUCCEEDED
