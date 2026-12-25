from __future__ import annotations

import importlib
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol


class RetryableFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class JobResult:
    job_id: str
    value: str
    attempts: int


class AuditRecorderPort(Protocol):
    events: list[Any]
    manifest: Any

    def event(self, event_type: Any, payload: dict[str, Any], *, producer: str | None = None) -> Any:
        ...


class AuditIndexPort(Protocol):
    def index(self, manifest: dict[str, Any], events: list[dict[str, Any]]) -> None:
        ...


def _coerce_event_type(event_type: str | Any) -> Any:
    if not isinstance(event_type, str):
        return event_type
    try:
        events_mod = importlib.import_module("aibpe.events")
        return events_mod.EventType(event_type)
    except ModuleNotFoundError:
        return event_type


class Orchestrator:
    def __init__(
        self,
        max_workers: int = 4,
        max_attempts: int = 2,
        *,
        audit_recorder: AuditRecorderPort | None = None,
        audit_index: AuditIndexPort | None = None,
        producer: str = "personal-ai-runtime",
    ):
        if max_workers < 1 or max_attempts < 1:
            raise ValueError("worker and attempt limits must be positive")
        self.max_workers = max_workers
        self.max_attempts = max_attempts
        self.audit_recorder = audit_recorder
        self.audit_index = audit_index
        self.producer = producer
        self._completed: dict[str, JobResult] = {}
        self._completed_lock = threading.Lock()
        self._audit_lock = threading.Lock()

    def record_event(
        self,
        event_type: str | Any,
        payload: Mapping[str, Any],
        *,
        producer: str | None = None,
    ) -> dict[str, Any] | None:
        if self.audit_recorder is None:
            return None
        resolved_type = _coerce_event_type(event_type)
        with self._audit_lock:
            event = self.audit_recorder.event(
                resolved_type,
                dict(payload),
                producer=producer or self.producer,
            )
        if hasattr(event, "to_dict"):
            return event.to_dict()
        return dict(event)

    def egress_audit_sink(self) -> Callable[[Mapping[str, Any]], dict[str, Any] | None]:
        """Return a sink compatible with FlightRecorderAuditEmitter that re-chains into audit_recorder."""

        def _sink(event: Mapping[str, Any]) -> dict[str, Any] | None:
            event_type = event["event_type"]
            payload = dict(event.get("payload", {}))
            producer = str(event.get("producer", "local_reasoning_fabric"))
            return self.record_event(event_type, payload, producer=producer)

        return _sink

    def flush_audit(self) -> None:
        if self.audit_recorder is None or self.audit_index is None:
            return
        with self._audit_lock:
            manifest = self.audit_recorder.manifest
            manifest_dict = manifest.to_dict() if hasattr(manifest, "to_dict") else dict(manifest)
            event_dicts = [
                event.to_dict() if hasattr(event, "to_dict") else dict(event)
                for event in self.audit_recorder.events
            ]
        self.audit_index.index(manifest_dict, event_dicts)

    def run(
        self,
        jobs: list[tuple[str, Callable[[], str]]],
    ) -> list[JobResult]:
        self.record_event("run.started", {"job_count": len(jobs)})
        status = "completed"
        error_type: str | None = None
        try:
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futures = [pool.submit(self._run_one, job_id, fn) for job_id, fn in jobs]
                return [future.result() for future in futures]
        except Exception as exc:
            status = "failed"
            error_type = type(exc).__name__
            raise
        finally:
            summary: dict[str, Any] = {"status": status}
            if error_type is not None:
                summary["error_type"] = error_type
            self.record_event("run.completed", summary)
            self.flush_audit()

    def _run_one(self, job_id: str, fn: Callable[[], str]) -> JobResult:
        with self._completed_lock:
            if job_id in self._completed:
                return self._completed[job_id]

        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                value = fn()
                result = JobResult(job_id, value, attempt)
                with self._completed_lock:
                    self._completed[job_id] = result
                self.record_event("tool.response", {"job_id": job_id, "attempts": attempt, "status": "ok"})
                return result
            except RetryableFailure as exc:
                last_error = exc

        raise RuntimeError(
            f"job '{job_id}' exhausted {self.max_attempts} attempts"
        ) from last_error
