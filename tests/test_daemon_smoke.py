"""End-to-end loopback HTTP daemon smoke test across all 4 repos."""

from __future__ import annotations

import hashlib
import http.client
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

egress_mod = pytest.importorskip("ai_fabric.egress")
aibpe_sqlite_mod = pytest.importorskip("aibpe.sqlite_store")
aibpe_verify_mod = pytest.importorskip("aibpe.verify")
mcp_ingest_mod = pytest.importorskip("sync_pipeline.mcp_ingest")
importers_mod = pytest.importorskip("sync_pipeline.importers")

from http.server import BaseHTTPRequestHandler, HTTPServer

from runtime.domain import PrivacyMode, Provider, ProviderKind, Workload
from runtime.edge import EdgeConfig, LoopbackEdge
from runtime.mcp_gateway import MCPGateway, MCPServerEntry, MCPToolEntry
from runtime.memory import ControlPlaneMemoryAdapter, HybridMemoryAdapter, MemoryStore
from runtime.policy import RuntimePolicy
from runtime.providers import OllamaModel
from runtime.routing import ModelRouter, RouteConfig
from runtime.server import MAX_REQUEST_BODY_BYTES, DaemonServices, create_server
from runtime.tools import EchoTool


class _MockOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/api/tags":
            resp = json.dumps({"models": [{"name": "gemma4:test"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        req_body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path == "/api/embeddings":
            prompt = str(req_body.get("prompt", "")).lower()
            vec = [1.0, 0.0, 0.0] if "zephyrlantern" in prompt or "lantern" in prompt else [0.0, 1.0, 0.0]
            resp = json.dumps({"embedding": vec}).encode("utf-8")
        else:
            resp = json.dumps({"response": f"ollama-ok:{req_body['prompt']}"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)


class _RecordingEscalationAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def invoke_redacted(self, provider: Provider, redacted_payload: dict) -> str:
        self.calls.append((provider.name, dict(redacted_payload)))
        return f"cloud-redacted:{provider.name}"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | bytes | None = None,
) -> tuple[int, dict[str, str], dict]:
    body: bytes | None
    req_headers = dict(headers or {})
    if isinstance(payload, bytes):
        body = payload
    elif payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    else:
        body = None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        data = json.loads(raw.decode("utf-8")) if raw else {}
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    finally:
        conn.close()


def _validate_event_v1(events: list[dict]) -> None:
    schema_path = Path(__file__).resolve().parents[2] / "ai-runtime-flight-recorder" / "schemas" / "event.v1.json"
    if not schema_path.exists():
        return
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
    for event in events:
        validator.validate(event)


def test_loopback_daemon_full_smoke(tmp_path: Path) -> None:
    token = "smoke-bearer-token"
    auth = {"Authorization": f"Bearer {token}"}
    runs_dir = tmp_path / "runs"
    flight_db = tmp_path / "flight.db"

    allowlist = egress_mod.HMACAllowlist("smoke-allowlist-secret")
    allowlist.add("approved-cloud", "https://api.approved.test/v1")
    kill_switch = egress_mod.GlobalKillSwitch(active=False)
    gate = egress_mod.EgressGate(
        allowlist=allowlist,
        redactor=egress_mod.Redactor(egress_mod.PrivacyPolicy(excluded_scopes=("private-vault",))),
        kill_switch=kill_switch,
        approval_hook=lambda details: "SUPERSECRET" not in json.dumps(details["payload"]),
    )
    router = ModelRouter(
        RouteConfig(
            providers_by_workload={
                Workload.CHAT: (Provider("local-default", ProviderKind.LOCAL, healthy=True),),
                Workload.REASONING: (Provider("approved-cloud", ProviderKind.MANAGED, healthy=True),),
            },
            endpoints_by_provider={"approved-cloud": "https://api.approved.test/v1"},
        ),
        RuntimePolicy(PrivacyMode.STANDARD),
        egress_gate=gate,
    )
    services = DaemonServices(
        edge=LoopbackEdge(EdgeConfig(bearer_token_sha256=_sha(token), rate_limit_per_minute=30)),
        memory_store=MemoryStore(tmp_path / "memory.db", tmp_path / "vault"),
        control_plane=ControlPlaneMemoryAdapter(tmp_path / "control.db"),
        hybrid_retriever=HybridMemoryAdapter(tmp_path / "hybrid.db"),
        embed_model="nomic-embed-text",
        router=router,
        audit_index=aibpe_sqlite_mod.SQLiteIndex(flight_db),
        audit_runs_dir=runs_dir,
        excluded_scopes=("private-vault",),
        kill_switch=kill_switch,
    )
    server = create_server("127.0.0.1", 0, services)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Auth boundary (401) & max body boundary (413)
        status, _, _ = _http_json(port, "GET", "/health")
        assert status == 401
        oversized = b'{"x":"' + (b"a" * MAX_REQUEST_BODY_BYTES) + b'"}'
        status, _, _ = _http_json(
            port,
            "POST",
            "/v1/route",
            headers={**auth, "Content-Type": "application/json"},
            payload=oversized,
        )
        assert status == 413

        # 2. Health check
        status, _, health = _http_json(port, "GET", "/health", headers=auth)
        assert status == 200 and health["ok"] is True and health["kill_switch_active"] is False

        # 3. Incremental MCP memory sync + quarantine + contradiction detection + replay
        sync_payload = {
            "envelope_schema": "ai-os-memory-sync/v1",
            "batch_id": "smoke-batch-1",
            "run_id": "smoke-sync-run",
            "connector": {"id": "chatgpt-local", "type": "chat", "account_id_hash": _sha("acct")},
            "cursor_before": None,
            "cursor_after": "cur-1",
            "idempotency_key": "idem-smoke-1",
            "records": [
                {
                    "record_id": "m-1",
                    "platform_identity": "acct",
                    "timestamp": "2026-12-25T14:30:00Z",
                    "role": "user",
                    "content_hash": _sha("claim one"),
                    "sensitivity": "project",
                    "state": "new",
                    "scope": "project",
                    "claims": [{"id": "c1", "statement": "Local daemon accepts loopback requests", "scope": "project"}],
                },
                {
                    "record_id": "m-2",
                    "platform_identity": "acct",
                    "timestamp": "2026-12-25T14:31:00Z",
                    "role": "assistant",
                    "content_hash": _sha("claim two"),
                    "sensitivity": "project",
                    "state": "new",
                    "scope": "project",
                    "claims": [{"id": "c2", "statement": "Local daemon does not accept loopback requests", "scope": "project"}],
                },
                {
                    "record_id": "m-secret",
                    "platform_identity": "acct",
                    "timestamp": "2026-12-25T14:32:00Z",
                    "role": "user",
                    "content_hash": _sha("secret"),
                    "sensitivity": "secret",
                    "state": "new",
                    "scope": "project",
                },
            ],
        }
        status, _, sync_res = _http_json(port, "POST", "/v1/memory/sync", headers=auth, payload=sync_payload)
        assert status == 200
        assert sync_res["accepted_count"] == 2
        assert sync_res["quarantined_count"] == 1
        assert sync_res["contradictions"] and sync_res["contradictions"][0]["status"] == "needs_review"

        # 4. Local-default route (200)
        status, _, local_res = _http_json(
            port,
            "POST",
            "/v1/route",
            headers=auth,
            payload={"run_id": "smoke-local", "workload": "chat", "task": "simple local task"},
        )
        assert status == 200 and local_res["route"] == "local" and local_res["provider"] == "local-default"

        # 5. Excluded privacy scope block (403, zero leak)
        status, _, blocked_res = _http_json(
            port,
            "POST",
            "/v1/route",
            headers=auth,
            payload={
                "run_id": "smoke-blocked",
                "workload": "reasoning",
                "task": "Summarize private-vault",
                "context": "jane.private@example.test SSN 123-45-6789",
                "risk_score": 95,
                "scope": "private-vault",
            },
        )
        assert status == 403 and blocked_res["route"] == "blocked"

        # 6. Approved redacted outbound escalation (200, secrets stripped)
        status, _, outbound_res = _http_json(
            port,
            "POST",
            "/v1/route",
            headers=auth,
            payload={
                "run_id": "smoke-outbound",
                "workload": "reasoning",
                "task": "Summarize notes",
                "context": "Email jane@example.com api_key=SUPERSECRET999 SSN 123-45-6789",
                "risk_score": 95,
                "requires_human_approval": True,
            },
        )
        assert status == 200 and outbound_res["route"] == "outbound" and outbound_res["approval"] == "approved"
        sanitized = json.dumps(outbound_res["payload"])
        for secret in ("SUPERSECRET999", "jane@example.com", "123-45-6789"):
            assert secret not in sanitized

        # 7. Audit endpoint + schema validation + `python -m aibpe verify` CLI check
        for run_id, forbidden in (
            ("smoke-sync-run", ()),
            ("smoke-local", ()),
            ("smoke-blocked", ("private-vault", "jane.private@example.test", "123-45-6789")),
            ("smoke-outbound", ("SUPERSECRET999", "jane@example.com", "123-45-6789")),
        ):
            status, _, audit = _http_json(port, "GET", f"/v1/audit/{run_id}", headers=auth)
            assert status == 200 and audit["ok"] is True, f"{run_id}: {audit}"
            _validate_event_v1(audit["events"])
            ok, msg = aibpe_verify_mod.verify_chain(audit["events"])
            assert ok, f"{run_id}: {msg}"
            serialized = json.dumps(audit["events"])
            for secret in forbidden:
                assert secret not in serialized, f"{run_id} leaked {secret!r}"

            proc = subprocess.run(
                [sys.executable, "-m", "aibpe", "verify", run_id, "--store", str(runs_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"aibpe verify failed for {run_id}: {proc.stderr or proc.stdout}"
            assert json.loads(proc.stdout)["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_phase4_execute_kill_switch_mcp_and_importer_recall(tmp_path: Path) -> None:
    token = "phase4-token"
    auth = {"Authorization": f"Bearer {token}"}
    runs_dir = tmp_path / "runs"
    flight_db = tmp_path / "flight.db"

    ollama_httpd = HTTPServer(("127.0.0.1", 0), _MockOllamaHandler)
    ollama_port = ollama_httpd.server_address[1]
    ollama_thread = threading.Thread(target=ollama_httpd.serve_forever, daemon=True)
    ollama_thread.start()

    allowlist = egress_mod.HMACAllowlist("phase4-secret")
    allowlist.add("approved-cloud", "https://api.approved.test/v1")
    kill_switch = egress_mod.GlobalKillSwitch(active=False)
    gate = egress_mod.EgressGate(
        allowlist=allowlist,
        redactor=egress_mod.Redactor(egress_mod.PrivacyPolicy(excluded_scopes=("private-vault",))),
        kill_switch=kill_switch,
        approval_hook=lambda details: "SUPERSECRET" not in json.dumps(details["payload"]),
    )
    router = ModelRouter(
        RouteConfig(
            providers_by_workload={
                Workload.CHAT: (Provider("ollama-local", ProviderKind.LOCAL, healthy=True),),
                Workload.REASONING: (Provider("approved-cloud", ProviderKind.MANAGED, healthy=True),),
            },
            endpoints_by_provider={"approved-cloud": "https://api.approved.test/v1"},
        ),
        RuntimePolicy(PrivacyMode.STANDARD),
        egress_gate=gate,
    )
    gateway = MCPGateway(
        approval_hook=lambda d: d["tool"] == "echo",
        capture_raw=False,
    )
    gateway.register_server(
        MCPServerEntry("local-mcp", "Local", "stdio", MCPGateway.hash_endpoint("stdio://local"))
    )
    gateway.register_tool(
        MCPToolEntry("echo", "local-mcp", frozenset({"tool:echo"}), approval_required=True),
        EchoTool(),
    )
    escalation = _RecordingEscalationAdapter()
    services = DaemonServices(
        edge=LoopbackEdge(EdgeConfig(bearer_token_sha256=_sha(token), rate_limit_per_minute=60)),
        memory_store=MemoryStore(tmp_path / "memory.db", tmp_path / "vault"),
        control_plane=ControlPlaneMemoryAdapter(tmp_path / "control.db"),
        hybrid_retriever=HybridMemoryAdapter(tmp_path / "hybrid.db"),
        embed_model="nomic-embed-text",
        router=router,
        audit_index=aibpe_sqlite_mod.SQLiteIndex(flight_db),
        audit_runs_dir=runs_dir,
        excluded_scopes=("private-vault",),
        kill_switch=kill_switch,
        local_model=OllamaModel(base_url=f"http://127.0.0.1:{ollama_port}", model="gemma4:test"),
        escalation_adapter=escalation,
        mcp_gateway=gateway,
    )
    server = create_server("127.0.0.1", 0, services)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Importer -> /v1/memory/sync -> /v1/execute local Ollama recall
        vault = tmp_path / "obsidian"
        vault.mkdir()
        (vault / "note.md").write_text(
            "---\nscope: project\n---\nProject codename is ZephyrLantern.\n"
            "Claim: Service runs locally\n",
            encoding="utf-8",
        )
        (vault / "conflict.md").write_text("Claim: Service does not run locally\n", encoding="utf-8")
        sync_env = importers_mod.export_markdown_payload(vault, timestamp="2026-12-25T15:00:00Z")
        sync_env["records"].append(
            {
                "record_id": "expired-1",
                "platform_identity": "expired.md",
                "timestamp": "2026-01-01T00:00:00Z",
                "role": "user",
                "content_hash": _sha("ZephyrLantern expired secret"),
                "sensitivity": "project",
                "state": "new",
                "scope": "project",
                "content": "ZephyrLantern expired cache",
                "ttl_expires_at": "2026-01-02T00:00:00Z",
            }
        )
        sync_env["run_id"] = "p4-sync"
        status, _, sync_res = _http_json(port, "POST", "/v1/memory/sync", headers=auth, payload=sync_env)
        assert status == 200 and sync_res["accepted_count"] == 3
        assert sync_res["contradictions"]

        # Hybrid search recalls ZephyrLantern via vector+BM25 and excludes expired TTL record
        status, _, search_res = _http_json(port, "GET", "/v1/memory/search?q=ZephyrLantern&scope=project", headers=auth)
        assert status == 200 and search_res["mode"] == "hybrid"
        hit_ids = [m["record_id"] for m in search_res["matches"]]
        assert "expired-1" not in hit_ids
        assert len(hit_ids) == 1

        status, _, exec_local = _http_json(
            port,
            "POST",
            "/v1/execute",
            headers=auth,
            payload={
                "run_id": "p4-exec-local",
                "task": "What is the codename?",
                "memory_query": "ZephyrLantern",
                "context_token_budget": 100,
            },
        )
        assert status == 200 and exec_local["route"] == "local"
        assert exec_local["retrieval_mode"] == "hybrid"
        assert exec_local["memory_hits"] == 1
        assert exec_local["contradictions"]
        assert "ZephyrLantern" in exec_local["output"]

        # 2. Gated redacted outbound escalation
        status, _, exec_cloud = _http_json(
            port,
            "POST",
            "/v1/execute",
            headers=auth,
            payload={
                "run_id": "p4-exec-cloud",
                "workload": "reasoning",
                "task": "Summarize status",
                "context": "api_key=SUPERSECRET999 email jane@example.com",
                "memory_query": "nonexistent_term_xyz",
                "risk_score": 95,
                "requires_human_approval": True,
            },
        )
        assert status == 200 and exec_cloud["route"] == "outbound"
        assert "SUPERSECRET999" not in json.dumps(escalation.calls)
        assert "jane@example.com" not in json.dumps(escalation.calls)

        # 3. /v1/mcp/invoke scope check + approved redacted invoke
        status, _, mcp_denied = _http_json(
            port,
            "POST",
            "/v1/mcp/invoke",
            headers=auth,
            payload={"run_id": "p4-mcp-deny", "tool_name": "echo", "arguments": {"value": "x"}, "scopes": []},
        )
        assert status == 403 and not mcp_denied["allowed"]

        status, _, mcp_ok = _http_json(
            port,
            "POST",
            "/v1/mcp/invoke",
            headers=auth,
            payload={
                "run_id": "p4-mcp-ok",
                "tool_name": "echo",
                "arguments": {"value": "SECRET_MCP_VAL"},
                "scopes": ["tool:echo"],
            },
        )
        assert status == 200 and mcp_ok["result"] == "SECRET_MCP_VAL"

        # 4. /v1/kill-switch halts both egress and /v1/mcp/invoke
        status, _, ks_on = _http_json(port, "POST", "/v1/kill-switch", headers=auth, payload={"run_id": "p4-ks-on", "active": True})
        assert status == 200 and ks_on["active"] is True

        status, _, exec_ks = _http_json(
            port,
            "POST",
            "/v1/execute",
            headers=auth,
            payload={"run_id": "p4-exec-ks", "workload": "reasoning", "task": "Escalate", "risk_score": 95},
        )
        assert status == 403 and "kill_switch_active" in exec_ks["reason"]

        status, _, mcp_ks = _http_json(
            port,
            "POST",
            "/v1/mcp/invoke",
            headers=auth,
            payload={"run_id": "p4-mcp-ks", "tool_name": "echo", "arguments": {"value": "y"}, "scopes": ["tool:echo"]},
        )
        assert status == 403 and mcp_ks["reason"] == "kill_switch_active"

        # 5. Verify hash chains + event.v1.json + `aibpe verify` CLI + zero secret leaks
        for run_id, forbidden in (
            ("p4-sync", ()),
            ("p4-exec-local", ()),
            ("p4-exec-cloud", ("SUPERSECRET999", "jane@example.com")),
            ("p4-mcp-deny", ()),
            ("p4-mcp-ok", ("SECRET_MCP_VAL",)),
            ("p4-ks-on", ()),
            ("p4-exec-ks", ()),
            ("p4-mcp-ks", ()),
        ):
            status, _, audit = _http_json(port, "GET", f"/v1/audit/{run_id}", headers=auth)
            assert status == 200 and audit["ok"] is True, run_id
            _validate_event_v1(audit["events"])
            raw_audit = json.dumps(audit["events"])
            for secret in forbidden:
                assert secret not in raw_audit, f"{run_id} leaked {secret}"
            proc = subprocess.run(
                [sys.executable, "-m", "aibpe", "verify", run_id, "--store", str(runs_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"{run_id}: {proc.stderr or proc.stdout}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ollama_httpd.shutdown()
        ollama_httpd.server_close()
        ollama_thread.join(timeout=5)
