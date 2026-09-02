from runtime.orchestrator import Orchestrator, RetryableFailure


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
