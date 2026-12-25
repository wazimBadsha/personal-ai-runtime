from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


class RetryableFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class JobResult:
    job_id: str
    value: str
    attempts: int


class Orchestrator:
    def __init__(self, max_workers: int = 4, max_attempts: int = 2):
        if max_workers < 1 or max_attempts < 1:
            raise ValueError("worker and attempt limits must be positive")
        self.max_workers = max_workers
        self.max_attempts = max_attempts
        self._completed: dict[str, JobResult] = {}

    def run(
        self,
        jobs: list[tuple[str, Callable[[], str]]],
    ) -> list[JobResult]:
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = [pool.submit(self._run_one, job_id, fn) for job_id, fn in jobs]
            return [future.result() for future in futures]

    def _run_one(self, job_id: str, fn: Callable[[], str]) -> JobResult:
        if job_id in self._completed:
            return self._completed[job_id]

        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                value = fn()
                result = JobResult(job_id, value, attempt)
                self._completed[job_id] = result
                return result
            except RetryableFailure as exc:
                last_error = exc

        raise RuntimeError(
            f"job '{job_id}' exhausted {self.max_attempts} attempts"
        ) from last_error
