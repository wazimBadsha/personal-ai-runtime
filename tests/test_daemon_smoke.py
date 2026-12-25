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

from runtime.domain import PrivacyMode, Provider, ProviderKind, Workload
from runtime.edge import EdgeConfig, LoopbackEdge
from runtime.memory import ControlPlaneMemoryAdapter, MemoryStore
from runtime.policy import RuntimePolicy
from runtime.routing import ModelRouter, RouteConfig
from runtime.server import MAX_REQUEST_BODY_BYTES, DaemonServices, create_server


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
