"""End-to-end cross-repo integration tests for PersonalAILocal.

Exercises:
  loopback bearer-authenticated edge guard
  -> badhusha-ai-os-memory SQLite control plane + contradiction detection
  -> local_reasoning_fabric EgressGate (blocked vs redacted outbound escalation)
  -> ai-runtime-flight-recorder Recorder + SQLiteIndex persistence
  -> aibpe.verify.verify_chain + event.v1.json validation

Skipped automatically in single-repo CI when sibling packages are not installed;
enforced in full-workspace runs where all 4 packages are editable-installed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

egress_mod = pytest.importorskip("ai_fabric.egress")
aibpe_recorder_mod = pytest.importorskip("aibpe.recorder")
aibpe_sqlite_mod = pytest.importorskip("aibpe.sqlite_store")
aibpe_verify_mod = pytest.importorskip("aibpe.verify")
contradictions_mod = pytest.importorskip("sync_pipeline.contradictions")

from runtime.domain import ModelRequest, Provider, ProviderKind, Workload
from runtime.edge import EdgeConfig, LoopbackEdge
from runtime.memory import ControlPlaneMemoryAdapter
from runtime.orchestrator import Orchestrator
from runtime.policy import RuntimePolicy
from runtime.routing import ModelRouter, RouteConfig, RoutingError

EgressGate = egress_mod.EgressGate
FlightRecorderAuditEmitter = egress_mod.FlightRecorderAuditEmitter
GlobalKillSwitch = egress_mod.GlobalKillSwitch
HMACAllowlist = egress_mod.HMACAllowlist
PrivacyPolicy = egress_mod.PrivacyPolicy
Redactor = egress_mod.Redactor
Recorder = aibpe_recorder_mod.Recorder
SQLiteIndex = aibpe_sqlite_mod.SQLiteIndex
verify_chain = aibpe_verify_mod.verify_chain


def _signed_allowlist() -> HMACAllowlist:
    allowlist = HMACAllowlist("e2e-allowlist-secret")
    allowlist.add("approved-cloud", "https://api.approved.test/v1")
    return allowlist


def _validate_against_sibling_schema(events: list[dict]) -> None:
    schema_path = Path(__file__).resolve().parents[2] / "ai-runtime-flight-recorder" / "schemas" / "event.v1.json"
    if not schema_path.exists():
        return
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    for event in events:
        validator.validate(event)


def _setup_memory(tmp_path: Path) -> tuple[ControlPlaneMemoryAdapter, list[dict]]:
    memory = ControlPlaneMemoryAdapter(tmp_path / "control_plane.db")
    memory.record_memory(
        record_id="mem-1",
        canonical_id="canon-1",
        scope="project",
        kind="fact",
        sensitivity="private",
        status="active",
        content_hash=hashlib.sha256(b"local memory note").hexdigest(),
        timestamp="2026-12-25T14:00:00Z",
    )
    memory.record_claim(
        claim_id="cl-1",
        statement="The local runtime allows outbound traffic",
        scope="project",
    )
    memory.record_claim(
        claim_id="cl-2",
        statement="The local runtime does not allow outbound traffic",
        scope="project",
    )
    contradictions = memory.detect_contradictions(scope="project")
    assert contradictions and contradictions[0]["status"] == "needs_review"
    return memory, contradictions


def test_e2e_blocked_excluded_scope_and_kill_switch(tmp_path: Path) -> None:
    token = "e2e-bearer-token"
    edge = LoopbackEdge(EdgeConfig(bearer_token_sha256=hashlib.sha256(token.encode()).hexdigest()))
    edge.guard("127.0.0.1", f"Bearer {token}")

    memory, contradictions = _setup_memory(tmp_path)
    index = SQLiteIndex(tmp_path / "flight.db")

    # Case 1: excluded privacy scope blocks fail-closed without leaking secrets
    run_id_scope = "e2e-blocked-scope"
    recorder_scope = Recorder(run_id_scope, root=tmp_path / "runs", producer="personal-ai-runtime")
    orchestrator_scope = Orchestrator(audit_recorder=recorder_scope, audit_index=index)
    gate_scope = EgressGate(
        allowlist=_signed_allowlist(),
        redactor=Redactor(PrivacyPolicy(excluded_scopes=("private-vault",))),
        audit_emitter=FlightRecorderAuditEmitter(orchestrator_scope.egress_audit_sink()),
    )
    router_scope = ModelRouter(
        RouteConfig(
            {Workload.REASONING: (Provider("approved-cloud", ProviderKind.MANAGED),)},
            {"approved-cloud": "https://api.approved.test/v1"},
        ),
        RuntimePolicy(),
        egress_gate=gate_scope,
    )

    def _blocked_scope_job() -> str:
        rec = memory.get_memory("mem-1")
        assert rec is not None
        orchestrator_scope.record_event(
            "memory.read",
            {"record_id": rec["id"], "sensitivity": rec["sensitivity"], "contradictions": len(contradictions)},
        )
        with pytest.raises(RoutingError, match="privacy_exclusion"):
            router_scope.resolve_with_egress(
                ModelRequest(Workload.REASONING, "Summarize private-vault"),
                run_id=run_id_scope,
                context="Contact private.user@example.test SSN 123-45-6789",
                risk_score=95,
                scope="private-vault",
            )
        return "blocked"

    results_scope = orchestrator_scope.run([("job-scope", _blocked_scope_job)])
    assert results_scope[0].value == "blocked"

    stored_scope = index.events_for_run(run_id_scope)
    assert stored_scope
    _validate_against_sibling_schema(stored_scope)
    ok, msg = verify_chain(stored_scope)
    assert ok, msg
    assert any(e["event_type"] == "egress.failed" for e in stored_scope)
    serialized_scope = json.dumps(stored_scope)
    for sensitive in ("private-vault", "private.user@example.test", "123-45-6789"):
        assert sensitive not in serialized_scope

    # Case 2: active kill switch blocks fail-closed before allowlist/redaction
    run_id_ks = "e2e-blocked-killswitch"
    recorder_ks = Recorder(run_id_ks, root=tmp_path / "runs", producer="personal-ai-runtime")
    orchestrator_ks = Orchestrator(audit_recorder=recorder_ks, audit_index=index)
    gate_ks = EgressGate(
        allowlist=_signed_allowlist(),
        kill_switch=GlobalKillSwitch(active=True),
        audit_emitter=FlightRecorderAuditEmitter(orchestrator_ks.egress_audit_sink()),
    )
    router_ks = ModelRouter(
        RouteConfig(
            {Workload.REASONING: (Provider("approved-cloud", ProviderKind.MANAGED),)},
            {"approved-cloud": "https://api.approved.test/v1"},
        ),
        RuntimePolicy(),
        egress_gate=gate_ks,
    )

    def _blocked_ks_job() -> str:
        with pytest.raises(RoutingError, match="kill_switch_active"):
            router_ks.resolve_with_egress(
                ModelRequest(Workload.REASONING, "Escalate analysis"),
                run_id=run_id_ks,
                risk_score=95,
            )
        return "blocked"

    orchestrator_ks.run([("job-ks", _blocked_ks_job)])
    stored_ks = index.events_for_run(run_id_ks)
    _validate_against_sibling_schema(stored_ks)
    ok, msg = verify_chain(stored_ks)
    assert ok, msg
    assert any(
        e["event_type"] == "egress.failed" and e["payload"].get("reason") == "kill_switch_active"
        for e in stored_ks
    )


def test_e2e_authenticated_redacted_outbound_escalation_persisted_chain(tmp_path: Path) -> None:
    token = "e2e-secret-token"
    edge = LoopbackEdge(EdgeConfig(bearer_token_sha256=hashlib.sha256(token.encode()).hexdigest()))
    with pytest.raises(PermissionError):
        edge.guard("10.0.0.5", f"Bearer {token}")
    edge.guard("127.0.0.1", f"Bearer {token}")

    memory, contradictions = _setup_memory(tmp_path)
    run_id = "e2e-outbound-redacted"
    recorder = Recorder(run_id, root=tmp_path / "runs", producer="personal-ai-runtime")
    index = SQLiteIndex(tmp_path / "flight.db")
    orchestrator = Orchestrator(audit_recorder=recorder, audit_index=index)

    approved_payloads: list[dict] = []

    def approval_hook(details: dict) -> bool:
        approved_payloads.append(details["payload"])
        return True

    gate = EgressGate(
        allowlist=_signed_allowlist(),
        approval_hook=approval_hook,
        audit_emitter=FlightRecorderAuditEmitter(orchestrator.egress_audit_sink()),
    )
    router = ModelRouter(
        RouteConfig(
            {Workload.REASONING: (Provider("approved-cloud", ProviderKind.MANAGED),)},
            {"approved-cloud": "https://api.approved.test/v1"},
        ),
        RuntimePolicy(),
        egress_gate=gate,
    )

    def _escalate_job() -> str:
        rec = memory.get_memory("mem-1")
        assert rec is not None
        orchestrator.record_event(
            "memory.read",
            {"record_id": rec["id"], "contradiction_count": len(contradictions)},
        )
        decision = router.resolve_with_egress(
            ModelRequest(Workload.REASONING, "Summarize findings"),
            run_id=run_id,
            context="Email jane@example.com api_key=SUPERSECRET999 SSN 123-45-6789",
            risk_score=90,
            requires_human_approval=True,
        )
        assert decision.allowed and decision.route == "outbound" and decision.approval == "approved"
        sanitized_text = json.dumps(decision.sanitized_payload)
        for secret in ("SUPERSECRET999", "jane@example.com", "123-45-6789"):
            assert secret not in sanitized_text
        return decision.route

    results = orchestrator.run([("job-escalate", _escalate_job)])
    assert results[0].value == "outbound"
    assert len(approved_payloads) == 1
    assert "SUPERSECRET999" not in json.dumps(approved_payloads[0])

    stored = index.events_for_run(run_id)
    _validate_against_sibling_schema(stored)
    ok, msg = verify_chain(stored)
    assert ok, msg
    assert [e["sequence"] for e in stored] == list(range(1, len(stored) + 1))
    assert {e["producer"] for e in stored} == {"personal-ai-runtime", "local_reasoning_fabric"}
    event_types = [e["event_type"] for e in stored]
    assert event_types == [
        "run.started",
        "memory.read",
        "policy.decision",
        "policy.decision",
        "egress.redacted",
        "approval.granted",
        "egress.response",
        "tool.response",
        "run.completed",
    ]
    serialized = json.dumps(stored)
    for secret in ("SUPERSECRET999", "jane@example.com", "123-45-6789"):
        assert secret not in serialized
