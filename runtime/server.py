"""Loopback-only stdlib HTTP daemon wiring auth, memory, routing, egress, and flight recorder."""

from __future__ import annotations

import importlib
import json
import os
import re
import socket
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import DaemonConfig
from .domain import (
    ExecutionContext,
    MemoryRecord,
    ModelRequest,
    PrivacyMode,
    Provider,
    ProviderKind,
    Workload,
)
from .edge import AuthError, LoopbackEdge, RateLimitError
from .memory import ControlPlaneMemoryAdapter, MemoryStore
from .orchestrator import Orchestrator
from .policy import RuntimePolicy
from .providers.ollama import EscalationAdapter, OllamaError, OllamaModel
from .routing import ModelRouter, RouteConfig, RoutingError

MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB
_AUDIT_RUN_RE = re.compile(r"^/v1/audit/([A-Za-z0-9._-]+)$")


@dataclass
class DaemonServices:
    edge: LoopbackEdge
    memory_store: MemoryStore | None = None
    control_plane: ControlPlaneMemoryAdapter | None = None
    router: ModelRouter | None = None
    audit_index: Any | None = None
    audit_runs_dir: Path | None = None
    policy_mode: str = PrivacyMode.STANDARD.value
    excluded_scopes: tuple[str, ...] = ()
    kill_switch: Any | None = None
    recorder_factory: Callable[[str], Any] | None = None
    sync_ingestor: Callable[..., dict[str, Any]] | None = None
    chain_verifier: Callable[[list[dict[str, Any]]], tuple[bool, str]] | None = None
    local_model: Any | None = None
    escalation_adapter: EscalationAdapter | None = None
    mcp_gateway: Any | None = None
    hybrid_retriever: Any | None = None
    embed_model: str | None = None
    default_context_token_budget: int = 500
    extra_metadata: dict[str, Any] = field(default_factory=dict)

    def _new_recorder(self, run_id: str) -> Any | None:
        if self.recorder_factory is not None:
            return self.recorder_factory(run_id)
        if self.audit_runs_dir is None:
            return None
        try:
            recorder_mod = importlib.import_module("aibpe.recorder")
        except ModuleNotFoundError:
            return None
        return recorder_mod.Recorder(
            run_id,
            root=self.audit_runs_dir,
            capture_raw=False,
            producer="personal-ai-runtime",
        )

    def _persist_recorder(self, recorder: Any | None) -> None:
        if recorder is None:
            return
        if hasattr(recorder, "save"):
            recorder.save()
        if self.audit_index is not None:
            manifest = recorder.manifest.to_dict() if hasattr(recorder.manifest, "to_dict") else dict(recorder.manifest)
            events = [e.to_dict() if hasattr(e, "to_dict") else dict(e) for e in recorder.events]
            self.audit_index.index(manifest, events)

    def _verify_chain(self, events: list[dict[str, Any]]) -> tuple[bool, str]:
        if self.chain_verifier is not None:
            return self.chain_verifier(events)
        try:
            verify_mod = importlib.import_module("aibpe.verify")
            return verify_mod.verify_chain(events)
        except ModuleNotFoundError:
            return False, "aibpe verifier unavailable"

    def _sync_ingest(self, payload: Mapping[str, Any], audit_sink: Callable[[str, dict[str, Any]], Any]) -> dict[str, Any]:
        if self.sync_ingestor is not None:
            return self.sync_ingestor(payload, excluded_scopes=self.excluded_scopes, audit_sink=audit_sink)
        if self.control_plane is None:
            raise RuntimeError("control_plane is not configured")
        ingest_mod = importlib.import_module("sync_pipeline.mcp_ingest")
        return ingest_mod.ingest_mcp_sync_payload(
            self.control_plane.db_path,
            payload,
            excluded_scopes=self.excluded_scopes,
            audit_sink=audit_sink,
        )

    def health(self) -> dict[str, Any]:
        kill_switch_active = False
        if self.kill_switch is not None and hasattr(self.kill_switch, "is_active"):
            kill_switch_active = bool(self.kill_switch.is_active())
        return {
            "ok": True,
            "policy_mode": self.policy_mode,
            "kill_switch_active": kill_switch_active,
        }

    def handle_memory_sync(self, body: Mapping[str, Any]) -> dict[str, Any]:
        run_id = str(body.get("run_id") or f"sync-{body.get('batch_id', uuid.uuid4().hex)}")
        recorder = self._new_recorder(run_id)
        orchestrator = Orchestrator(audit_recorder=recorder, audit_index=self.audit_index)

        def _audit_sink(event_type: str, event_payload: dict[str, Any]) -> None:
            orchestrator.record_event(event_type, event_payload, producer="badhusha-ai-os-memory")

        try:
            result = self._sync_ingest(body, _audit_sink)
            result["run_id"] = run_id
            if self.memory_store is not None and not result.get("replayed"):
                records = body.get("records", ())
                if isinstance(records, list):
                    for rec in records:
                        if not isinstance(rec, Mapping):
                            continue
                        content = rec.get("content")
                        sensitivity = str(rec.get("sensitivity", ""))
                        state = str(rec.get("state", "new"))
                        scope = str(rec.get("scope", ""))
                        if (
                            not isinstance(content, str)
                            or not content.strip()
                            or sensitivity == "secret"
                            or state in {"quarantined", "rejected"}
                            or scope in self.excluded_scopes
                            or "[REDACTED-SECRET]" in content
                        ):
                            continue
                        record_id = str(rec.get("record_id") or "") or None
                        source_name = str(body.get("connector", {}).get("id", "mcp"))
                        self.memory_store.put(
                            MemoryRecord(
                                record_id=record_id,
                                source=source_name,
                                provenance=str(rec.get("provenance") or rec.get("platform_identity") or "mcp-sync"),
                                content=content,
                            )
                        )
                        if self.hybrid_retriever is not None and record_id:
                            self.hybrid_retriever.upsert_document(
                                record_id,
                                content,
                                source=source_name,
                                scope=scope or "project",
                                sensitivity=sensitivity or "project",
                                pinned=bool(rec.get("pinned", False)),
                                ttl_expires_at=rec.get("ttl_expires_at"),
                                updated_at=str(rec.get("timestamp")) if rec.get("timestamp") else None,
                            )
                            if self.local_model is not None and hasattr(self.local_model, "embed"):
                                try:
                                    vec = self.local_model.embed(content, model=self.embed_model)
                                    self.hybrid_retriever.upsert_embedding(
                                        record_id,
                                        self.embed_model or getattr(self.local_model, "model", "default"),
                                        vec,
                                    )
                                except (OllamaError, OSError, ValueError):
                                    pass
            return result
        finally:
            self._persist_recorder(recorder)

    def _retrieve_memory(
        self,
        query: str,
        limit: int,
        *,
        scope: str | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        if self.hybrid_retriever is not None and query.strip():
            query_vector: list[float] | None = None
            embed_model = self.embed_model or getattr(self.local_model, "model", None)
            if self.local_model is not None and hasattr(self.local_model, "embed"):
                try:
                    query_vector = self.local_model.embed(query, model=embed_model)
                except (OllamaError, OSError, ValueError):
                    query_vector = None
            allowed = (scope,) if scope else None
            hits = self.hybrid_retriever.search(
                query,
                query_vector=query_vector,
                model=embed_model,
                allowed_scopes=allowed,
                excluded_scopes=self.excluded_scopes,
                blocked_sensitivities=("secret",),
                limit=limit,
            )
            mode = "hybrid" if query_vector is not None and any(h.get("vector_rank") is not None for h in hits) else "fts5"
            return hits, mode
        if self.memory_store is not None:
            hits = [
                {
                    "record_id": rec.record_id,
                    "source": rec.source,
                    "provenance": rec.provenance,
                    "content": rec.content,
                }
                for rec in sorted(self.memory_store.search(query, limit=limit), key=lambda r: r.record_id or "")
            ]
            return hits, "fts5"
        return [], "none"

    def handle_memory_search(self, query: str, limit: int, *, scope: str | None = None) -> dict[str, Any]:
        matches, mode = self._retrieve_memory(query, limit, scope=scope)
        contradictions: list[dict[str, Any]] = []
        if self.control_plane is not None:
            try:
                contradictions = self.control_plane.detect_contradictions(scope=scope)
            except ModuleNotFoundError:
                contradictions = []
        return {
            "query": query,
            "mode": mode,
            "matches": matches,
            "contradictions": contradictions,
        }

    def handle_route(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.router is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "router_unavailable"}

        task = body.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a non-empty string")
        workload_raw = str(body.get("workload", Workload.REASONING.value))
        workload = Workload(workload_raw)
        run_id = str(body.get("run_id") or f"route-{uuid.uuid4().hex}")
        context = str(body.get("context", ""))
        extra_payload = body.get("payload")
        if extra_payload is not None and not isinstance(extra_payload, Mapping):
            raise ValueError("payload must be an object")
        risk_score = float(body.get("risk_score", 0.0))
        complexity = float(body.get("complexity", 0.0))
        scope = str(body["scope"]) if body.get("scope") is not None else None
        requires_approval = bool(body.get("requires_human_approval", False))
        force_escalation = bool(body.get("force_escalation", False))
        task_type = str(body.get("task_type", "general"))

        recorder = self._new_recorder(run_id)
        orchestrator = Orchestrator(audit_recorder=recorder, audit_index=self.audit_index)
        previous_emitter = getattr(self.router.egress_gate, "audit_emitter", None)
        route_lock = self.extra_metadata.setdefault("_route_lock", threading.Lock())

        status_code = HTTPStatus.OK
        response_body: dict[str, Any] = {}

        with route_lock:
            if self.router.egress_gate is not None:
                egress_mod = importlib.import_module("ai_fabric.egress")
                self.router.egress_gate.audit_emitter = egress_mod.FlightRecorderAuditEmitter(
                    orchestrator.egress_audit_sink()
                )
            try:
                def _route_job() -> str:
                    orchestrator.record_event(
                        "memory.read",
                        {"has_context": bool(context), "scope_set": scope is not None},
                    )
                    decision = self.router.resolve_with_egress(
                        ModelRequest(workload=workload, payload=task),
                        run_id=run_id,
                        context=context,
                        extra_payload=extra_payload,
                        risk_score=risk_score,
                        complexity=complexity,
                        task_type=task_type,
                        scope=scope,
                        force_escalation=force_escalation,
                        requires_human_approval=requires_approval,
                    )
                    response_body.update(
                        {
                            "run_id": run_id,
                            "allowed": decision.allowed,
                            "provider": decision.provider.name,
                            "route": decision.route,
                            "reason": decision.reason,
                            "approval": decision.approval,
                            "redactions": decision.redactions,
                            "payload": decision.sanitized_payload,
                        }
                    )
                    return decision.route

                try:
                    orchestrator.run([("route", _route_job)])
                except RoutingError as exc:
                    status_code = HTTPStatus.FORBIDDEN
                    response_body.clear()
                    response_body.update(
                        {
                            "run_id": run_id,
                            "allowed": False,
                            "route": "blocked",
                            "reason": str(exc),
                        }
                    )
            finally:
                if self.router.egress_gate is not None and previous_emitter is not None:
                    self.router.egress_gate.audit_emitter = previous_emitter
                if recorder is not None and hasattr(recorder, "save"):
                    recorder.save()

        return int(status_code), response_body

    def _is_kill_switch_active(self) -> bool:
        if self.kill_switch is not None and hasattr(self.kill_switch, "is_active"):
            return bool(self.kill_switch.is_active())
        return bool(self.extra_metadata.get("kill_switch_active", False))

    def handle_kill_switch(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        run_id = str(body.get("run_id") or f"ks-{uuid.uuid4().hex}")
        action = str(body.get("action", "")).lower()
        if "active" in body:
            if not isinstance(body["active"], bool):
                raise ValueError("active must be a boolean")
            target_state: bool | None = body["active"]
            action = "activate" if target_state else "deactivate"
        elif action == "activate":
            target_state = True
        elif action == "deactivate":
            target_state = False
        elif action in {"", "status"}:
            action = "status"
            target_state = None
        else:
            raise ValueError("action must be 'activate', 'deactivate', or 'status'")

        if target_state is not None:
            if self.kill_switch is not None:
                if hasattr(self.kill_switch, "set_active"):
                    self.kill_switch.set_active(target_state)
                elif target_state and hasattr(self.kill_switch, "activate"):
                    self.kill_switch.activate()
                elif not target_state and hasattr(self.kill_switch, "deactivate"):
                    self.kill_switch.deactivate()
            self.extra_metadata["kill_switch_active"] = target_state

        active = self._is_kill_switch_active()
        recorder = self._new_recorder(run_id)
        if recorder is not None:
            orchestrator = Orchestrator(audit_recorder=recorder, audit_index=self.audit_index)
            orchestrator.record_event("run.started", {"endpoint": "/v1/kill-switch"})
            orchestrator.record_event(
                "policy.decision",
                {"control": "kill_switch", "action": action, "active": active},
            )
            orchestrator.record_event("run.completed", {"status": "completed"})
            self._persist_recorder(recorder)

        return HTTPStatus.OK, {"ok": True, "run_id": run_id, "action": action, "active": active}

    def handle_mcp_invoke(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.mcp_gateway is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "mcp_gateway_unavailable"}

        tool_name = body.get("tool_name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")
        arguments = body.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise TypeError("arguments must be an object")
        raw_scopes = body.get("scopes", [])
        if not isinstance(raw_scopes, list) or not all(isinstance(s, str) for s in raw_scopes):
            raise ValueError("scopes must be a list of strings")
        run_id = str(body.get("run_id") or f"mcp-{uuid.uuid4().hex}")
        job_id = str(body.get("job_id") or run_id)

        recorder = self._new_recorder(run_id)
        orchestrator = Orchestrator(audit_recorder=recorder, audit_index=self.audit_index)
        orchestrator.record_event("run.started", {"endpoint": "/v1/mcp/invoke", "tool": tool_name})

        if self._is_kill_switch_active():
            orchestrator.record_event(
                "policy.decision",
                {"control": "kill_switch", "allowed": False, "tool": tool_name, "reason": "kill_switch_active"},
            )
            orchestrator.record_event("run.completed", {"status": "blocked"})
            self._persist_recorder(recorder)
            return HTTPStatus.FORBIDDEN, {
                "run_id": run_id,
                "allowed": False,
                "reason": "kill_switch_active",
            }

        mcp_lock = self.extra_metadata.setdefault("_mcp_lock", threading.Lock())
        status_code = HTTPStatus.OK
        response_body: dict[str, Any] = {}
        with mcp_lock:
            prev_sink = getattr(self.mcp_gateway, "audit_sink", None)
            prev_raw = getattr(self.mcp_gateway, "capture_raw", False)
            self.mcp_gateway.audit_sink = lambda et, payload, prod: orchestrator.record_event(
                et, payload, producer=prod
            )
            self.mcp_gateway.capture_raw = False
            try:
                result = self.mcp_gateway.invoke(
                    tool_name,
                    dict(arguments),
                    ExecutionContext(job_id=job_id, scopes=set(raw_scopes)),
                )
                response_body = {"run_id": run_id, "allowed": True, "tool": tool_name, "result": result}
                orchestrator.record_event("run.completed", {"status": "completed"})
            except PermissionError as exc:
                status_code = HTTPStatus.FORBIDDEN
                response_body = {"run_id": run_id, "allowed": False, "tool": tool_name, "reason": str(exc)}
                orchestrator.record_event("run.completed", {"status": "blocked"})
            except KeyError as exc:
                status_code = HTTPStatus.NOT_FOUND
                response_body = {"run_id": run_id, "error": str(exc)}
                orchestrator.record_event("run.completed", {"status": "failed"})
            finally:
                self.mcp_gateway.audit_sink = prev_sink
                self.mcp_gateway.capture_raw = prev_raw
                self._persist_recorder(recorder)
        return int(status_code), response_body

    def handle_execute(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.router is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "router_unavailable"}

        task = body.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be a non-empty string")
        workload = Workload(str(body.get("workload", Workload.CHAT.value)))
        run_id = str(body.get("run_id") or f"exec-{uuid.uuid4().hex}")
        user_context = str(body.get("context", ""))
        memory_query = str(body.get("memory_query", task))
        extra_payload = body.get("payload")
        if extra_payload is not None and not isinstance(extra_payload, Mapping):
            raise ValueError("payload must be an object")
        risk_score = float(body.get("risk_score", 0.0))
        complexity = float(body.get("complexity", 0.0))
        scope = str(body["scope"]) if body.get("scope") is not None else None
        requires_approval = bool(body.get("requires_human_approval", False))
        force_escalation = bool(body.get("force_escalation", False))
        task_type = str(body.get("task_type", "general"))
        token_budget = int(body.get("context_token_budget", self.default_context_token_budget))
        if token_budget < 0:
            raise ValueError("context_token_budget must be non-negative")
        max_context_chars = token_budget * 4

        memory_matches, retrieval_mode = self._retrieve_memory(memory_query, 10, scope=scope)

        contradictions: list[dict[str, Any]] = []
        if self.control_plane is not None:
            try:
                contradictions = self.control_plane.detect_contradictions(scope=scope)
            except ModuleNotFoundError:
                contradictions = []

        context_parts: list[str] = []
        if user_context:
            context_parts.append(user_context)
        for item in memory_matches:
            context_parts.append(f"[{item['source']}] {item['content']}")
        full_context = "\n".join(context_parts)
        truncated = len(full_context) > max_context_chars
        bounded_context = full_context[:max_context_chars]

        recorder = self._new_recorder(run_id)
        orchestrator = Orchestrator(audit_recorder=recorder, audit_index=self.audit_index)
        previous_emitter = getattr(self.router.egress_gate, "audit_emitter", None)
        route_lock = self.extra_metadata.setdefault("_route_lock", threading.Lock())
        status_code = HTTPStatus.OK
        response_body: dict[str, Any] = {}

        with route_lock:
            if self.router.egress_gate is not None:
                egress_mod = importlib.import_module("ai_fabric.egress")
                self.router.egress_gate.audit_emitter = egress_mod.FlightRecorderAuditEmitter(
                    orchestrator.egress_audit_sink()
                )
            try:
                def _exec_job() -> str:
                    orchestrator.record_event(
                        "memory.read",
                        {
                            "hit_count": len(memory_matches),
                            "retrieval_mode": retrieval_mode,
                            "contradiction_count": len(contradictions),
                            "scope_set": scope is not None,
                        },
                    )
                    orchestrator.record_event(
                        "context.retrieved",
                        {
                            "context_chars": len(bounded_context),
                            "token_budget": token_budget,
                            "truncated": truncated,
                        },
                    )
                    decision = self.router.resolve_with_egress(
                        ModelRequest(workload=workload, payload=task),
                        run_id=run_id,
                        context=bounded_context,
                        extra_payload=extra_payload,
                        risk_score=risk_score,
                        complexity=complexity,
                        task_type=task_type,
                        scope=scope,
                        force_escalation=force_escalation,
                        requires_human_approval=requires_approval,
                    )
                    if decision.route == "local":
                        if self.local_model is None:
                            raise RuntimeError("local_model_unavailable")
                        prompt = f"Context:\n{bounded_context}\n\nTask:\n{task}" if bounded_context else task
                        orchestrator.record_event(
                            "model.requested",
                            {"provider": decision.provider.name, "route": "local", "prompt_chars": len(prompt)},
                        )
                        output = self.local_model.generate(ModelRequest(workload=workload, payload=prompt))
                    else:
                        if self.escalation_adapter is None:
                            raise RuntimeError("escalation_adapter_unavailable")
                        orchestrator.record_event(
                            "model.requested",
                            {"provider": decision.provider.name, "route": "outbound", "redacted": True},
                        )
                        output = self.escalation_adapter.invoke_redacted(
                            decision.provider,
                            decision.sanitized_payload,
                        )
                    orchestrator.record_event(
                        "model.response",
                        {"provider": decision.provider.name, "route": decision.route, "output_chars": len(output)},
                    )
                    orchestrator.record_event(
                        "model.final",
                        {"provider": decision.provider.name, "route": decision.route, "status": "ok"},
                    )
                    response_body.update(
                        {
                            "run_id": run_id,
                            "allowed": True,
                            "provider": decision.provider.name,
                            "route": decision.route,
                            "reason": decision.reason,
                            "approval": decision.approval,
                            "redactions": decision.redactions,
                            "memory_hits": len(memory_matches),
                            "retrieval_mode": retrieval_mode,
                            "contradictions": contradictions,
                            "context_truncated": truncated,
                            "output": output,
                        }
                    )
                    return output

                try:
                    orchestrator.run([("execute", _exec_job)])
                except RoutingError as exc:
                    status_code = HTTPStatus.FORBIDDEN
                    response_body = {
                        "run_id": run_id,
                        "allowed": False,
                        "route": "blocked",
                        "reason": str(exc),
                        "contradictions": contradictions,
                    }
                except OllamaError as exc:
                    status_code = HTTPStatus.BAD_GATEWAY
                    response_body = {"run_id": run_id, "error": str(exc)}
                except RuntimeError as exc:
                    status_code = HTTPStatus.SERVICE_UNAVAILABLE
                    response_body = {"run_id": run_id, "error": str(exc)}
            finally:
                if self.router.egress_gate is not None and previous_emitter is not None:
                    self.router.egress_gate.audit_emitter = previous_emitter
                if recorder is not None and hasattr(recorder, "save"):
                    recorder.save()

        return int(status_code), response_body

    def handle_audit_get(self, run_id: str) -> tuple[int, dict[str, Any]]:
        if self.audit_index is None or not hasattr(self.audit_index, "events_for_run"):
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "audit_index_unavailable"}
        events = self.audit_index.events_for_run(run_id)
        if not events:
            return HTTPStatus.NOT_FOUND, {"error": "run_not_found", "run_id": run_id}
        ok, message = self._verify_chain(events)
        return HTTPStatus.OK, {
            "run_id": run_id,
            "ok": ok,
            "message": message,
            "event_count": len(events),
            "events": events,
        }


class LoopbackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        services: DaemonServices,
        *,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    ):
        if not LoopbackEdge._is_loopback(server_address[0]):
            raise ValueError("HTTP daemon must bind to a loopback address only")
        self.services = services
        self.max_body_bytes = max_body_bytes
        super().__init__(server_address, _RuntimeRequestHandler)


class _RuntimeRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Mapping[str, Any], extra_headers: Mapping[str, str] | None = None) -> None:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _authorize(self) -> bool:
        server: LoopbackHTTPServer = self.server  # type: ignore[assignment]
        host = self.client_address[0]
        auth = self.headers.get("Authorization")
        try:
            server.services.edge.guard(host, auth)
            return True
        except RateLimitError as exc:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "rate_limit_exceeded"},
                {"Retry-After": str(exc.retry_after_seconds)},
            )
            return False
        except AuthError:
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "unauthorized"},
                {"WWW-Authenticate": "Bearer"},
            )
            return False
        except PermissionError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
            return False

    def _read_json_body(self) -> Mapping[str, Any] | None:
        server: LoopbackHTTPServer = self.server  # type: ignore[assignment]
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "content_length_required"})
            return None
        try:
            length = int(raw_length)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_content_length"})
            return None
        if length < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_content_length"})
            return None
        if length > server.max_body_bytes:
            self.close_connection = True
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "payload_too_large"},
                {"Connection": "close"},
            )
            self._drain_bounded(min(length, server.max_body_bytes * 4))
            return None
        data = self.rfile.read(length)
        if len(data) > server.max_body_bytes:
            self.close_connection = True
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "payload_too_large"},
                {"Connection": "close"},
            )
            return None
        try:
            parsed = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return None
        if not isinstance(parsed, Mapping):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "json_object_required"})
            return None
        return parsed

    def _drain_bounded(self, remaining: int) -> None:
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        chunk = 65536
        while remaining > 0:
            try:
                data = self.rfile.read(min(remaining, chunk))
            except OSError:
                break
            if not data:
                break
            remaining -= len(data)

    def do_GET(self) -> None:
        if not self._authorize():
            return
        server: LoopbackHTTPServer = self.server  # type: ignore[assignment]
        parsed = urlparse(self.path)

        if parsed.path == "/health":
            self._send_json(HTTPStatus.OK, server.services.health())
            return

        if parsed.path == "/v1/memory/search":
            params = parse_qs(parsed.query)
            query = params.get("q", [""])[0]
            scope = params.get("scope", [None])[0]
            raw_limit = params.get("limit", ["10"])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_limit"})
                return
            limit = max(1, min(100, limit))
            self._send_json(HTTPStatus.OK, server.services.handle_memory_search(query, limit, scope=scope))
            return

        match = _AUDIT_RUN_RE.match(parsed.path)
        if match is not None:
            status, body = server.services.handle_audit_get(match.group(1))
            self._send_json(status, body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._authorize():
            return
        body = self._read_json_body()
        if body is None:
            return
        server: LoopbackHTTPServer = self.server  # type: ignore[assignment]
        parsed = urlparse(self.path)

        try:
            if parsed.path == "/v1/memory/sync":
                result = server.services.handle_memory_sync(body)
                self._send_json(HTTPStatus.OK, result)
                return

            if parsed.path == "/v1/route":
                status, result = server.services.handle_route(body)
                self._send_json(status, result)
                return

            if parsed.path == "/v1/execute":
                status, result = server.services.handle_execute(body)
                self._send_json(status, result)
                return

            if parsed.path == "/v1/kill-switch":
                status, result = server.services.handle_kill_switch(body)
                self._send_json(status, result)
                return

            if parsed.path == "/v1/mcp/invoke":
                status, result = server.services.handle_mcp_invoke(body)
                self._send_json(status, result)
                return
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except ModuleNotFoundError:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "integration_package_missing"})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})


def create_server(
    host: str,
    port: int,
    services: DaemonServices,
    *,
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> LoopbackHTTPServer:
    return LoopbackHTTPServer((host, port), services, max_body_bytes=max_body_bytes)


def build_default_services(
    config: DaemonConfig,
    *,
    data_dir: str | Path = ".personal-ai-runtime",
    excluded_scopes: tuple[str, ...] = (),
    allowlist_secret: str | None = None,
    approved_providers: Mapping[str, str] | None = None,
    approval_hook: Callable[[Mapping[str, Any]], bool] | None = None,
    kill_switch_active: bool = False,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    ollama_timeout: float = 180.0,
) -> DaemonServices:
    """Wire default local-first services using optional sibling packages when installed."""
    resolved_ollama_url = ollama_url or os.environ.get("PERSONAL_AI_RUNTIME_OLLAMA_URL") or "http://127.0.0.1:11434"
    resolved_ollama_model = ollama_model or os.environ.get("PERSONAL_AI_RUNTIME_OLLAMA_MODEL") or "qwen3-vl:4b"
    local_model = OllamaModel(
        base_url=resolved_ollama_url,
        model=resolved_ollama_model,
        timeout=ollama_timeout,
    )

    base = Path(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    memory_store = MemoryStore(base / "memory.db", base / "vault")

    control_plane: ControlPlaneMemoryAdapter | None = None
    try:
        control_plane = ControlPlaneMemoryAdapter(base / "control_plane.db")
    except FileNotFoundError:
        control_plane = None

    audit_index = None
    audit_runs_dir: Path | None = None
    try:
        sqlite_mod = importlib.import_module("aibpe.sqlite_store")
        audit_index = sqlite_mod.SQLiteIndex(base / "flight_recorder.db")
        audit_runs_dir = base / "runs"
        audit_runs_dir.mkdir(parents=True, exist_ok=True)
    except ModuleNotFoundError:
        audit_index = None

    kill_switch = None
    egress_gate = None
    try:
        egress_mod = importlib.import_module("ai_fabric.egress")
        kill_switch = egress_mod.GlobalKillSwitch(active=kill_switch_active)
        allowlist = egress_mod.HMACAllowlist(allowlist_secret or uuid.uuid4().hex)
        for prov, endpoint in (approved_providers or {}).items():
            allowlist.add(prov, endpoint)
        egress_gate = egress_mod.EgressGate(
            allowlist=allowlist,
            redactor=egress_mod.Redactor(egress_mod.PrivacyPolicy(excluded_scopes=excluded_scopes)),
            kill_switch=kill_switch,
            approval_hook=approval_hook,
        )
    except ModuleNotFoundError:
        egress_gate = None

    providers: list[Provider] = [Provider("local-default", ProviderKind.LOCAL, healthy=True)]
    endpoints: dict[str, str] = {}
    for prov, endpoint in (approved_providers or {}).items():
        providers.append(Provider(prov, ProviderKind.MANAGED, healthy=True))
        endpoints[prov] = endpoint

    router = ModelRouter(
        RouteConfig(
            providers_by_workload={
                Workload.CHAT: tuple(providers),
                Workload.REASONING: tuple(providers),
                Workload.EMBEDDING: (providers[0],),
                Workload.VISION: (providers[0],),
            },
            endpoints_by_provider=endpoints,
        ),
        RuntimePolicy(PrivacyMode.STANDARD),
        egress_gate=egress_gate,
    )

    return DaemonServices(
        edge=LoopbackEdge(config.edge),
        memory_store=memory_store,
        control_plane=control_plane,
        router=router,
        audit_index=audit_index,
        audit_runs_dir=audit_runs_dir,
        policy_mode=PrivacyMode.STANDARD.value,
        excluded_scopes=excluded_scopes,
        kill_switch=kill_switch,
        local_model=local_model,
    )
