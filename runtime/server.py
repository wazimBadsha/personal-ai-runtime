"""Loopback-only stdlib HTTP daemon wiring auth, memory, routing, egress, and flight recorder."""

from __future__ import annotations

import importlib
import json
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
from .domain import ModelRequest, PrivacyMode, Provider, ProviderKind, Workload
from .edge import AuthError, LoopbackEdge, RateLimitError
from .memory import ControlPlaneMemoryAdapter, MemoryStore
from .orchestrator import Orchestrator
from .policy import RuntimePolicy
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
            return result
        finally:
            self._persist_recorder(recorder)

    def handle_memory_search(self, query: str, limit: int) -> dict[str, Any]:
        matches = []
        if self.memory_store is not None:
            matches = [
                {
                    "record_id": rec.record_id,
                    "source": rec.source,
                    "provenance": rec.provenance,
                    "content": rec.content,
                }
                for rec in self.memory_store.search(query, limit=limit)
            ]
        contradictions: list[dict[str, Any]] = []
        if self.control_plane is not None:
            try:
                contradictions = self.control_plane.detect_contradictions()
            except ModuleNotFoundError:
                contradictions = []
        return {
            "query": query,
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
            raw_limit = params.get("limit", ["10"])[0]
            try:
                limit = int(raw_limit)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_limit"})
                return
            limit = max(1, min(100, limit))
            self._send_json(HTTPStatus.OK, server.services.handle_memory_search(query, limit))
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
) -> DaemonServices:
    """Wire default local-first services using optional sibling packages when installed."""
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
    )
