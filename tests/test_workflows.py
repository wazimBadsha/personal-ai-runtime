import pytest

from runtime.workflows import WorkflowState, WorkflowStore


def test_workflow_state_machine_is_durable(tmp_path):
    path = tmp_path / "workflow.db"
    store = WorkflowStore(path)
    store.create("wf-1")
    store.transition("wf-1", WorkflowState.RUNNING)
    store.transition("wf-1", WorkflowState.SUCCEEDED)

    reopened = WorkflowStore(path)
    workflow = reopened.get("wf-1")
    assert workflow.state is WorkflowState.SUCCEEDED
    assert workflow.attempts == 1


def test_invalid_terminal_transition_is_rejected(tmp_path):
    store = WorkflowStore(tmp_path / "workflow.db")
    store.create("wf-1")
    store.transition("wf-1", WorkflowState.RUNNING)
    store.transition("wf-1", WorkflowState.SUCCEEDED)

    with pytest.raises(ValueError):
        store.transition("wf-1", WorkflowState.RUNNING)
