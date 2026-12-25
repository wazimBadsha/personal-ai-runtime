from runtime.orchestrator import Orchestrator, RetryableFailure


class _StubRecorder:
    def __init__(self) -> None:
        self.manifest = {"run_id": "stub-run", "created_at_ns": 1}
        self.events: list[dict] = []

    def event(self, event_type, payload, *, producer=None):
        entry = {
            "run_id": "stub-run",
            "sequence": len(self.events) + 1,
            "event_type": event_type,
            "payload": payload,
            "producer": producer,
        }
        self.events.append(entry)
        return entry


class _StubIndex:
    def __init__(self) -> None:
        self.calls: list[tuple[dict, list[dict]]] = []

    def index(self, manifest, events):
        self.calls.append((manifest, list(events)))


def test_orchestrator_retries_and_bounds_attempts():
    state = {"calls": 0}

    def job():
        state["calls"] += 1
        if state["calls"] == 1:
            raise RetryableFailure("temporary")
        return "ok"

    result = Orchestrator(max_workers=1, max_attempts=2).run([("job-1", job)])
    assert result[0].value == "ok"
    assert result[0].attempts == 2


def test_orchestrator_is_idempotent():
    state = {"calls": 0}

    def job():
        state["calls"] += 1
        return "ok"

    orchestrator = Orchestrator(max_workers=1)
    assert orchestrator.run([("job-1", job)])[0].value == "ok"
    assert orchestrator.run([("job-1", job)])[0].value == "ok"
    assert state["calls"] == 1


def test_orchestrator_concurrent_jobs_record_contiguous_audit_events():
    recorder = _StubRecorder()
    index = _StubIndex()
    orchestrator = Orchestrator(max_workers=4, audit_recorder=recorder, audit_index=index)
    jobs = [(f"job-{i}", lambda idx=i: f"val-{idx}") for i in range(12)]

    results = orchestrator.run(jobs)

    assert len(results) == 12
    assert len(recorder.events) == 14
    assert [e["sequence"] for e in recorder.events] == list(range(1, 15))
    assert recorder.events[0]["event_type"] == "run.started"
    assert recorder.events[-1]["event_type"] == "run.completed"
    assert len(index.calls) == 1
