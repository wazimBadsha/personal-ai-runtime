from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class WorkflowState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class Workflow:
    workflow_id: str
    state: WorkflowState
    attempts: int


class WorkflowStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                )
                """
            )

    def create(self, workflow_id: str) -> Workflow:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                "INSERT INTO workflows(workflow_id, state, attempts) VALUES (?, ?, 0)",
                (workflow_id, WorkflowState.PENDING.value),
            )
        return self.get(workflow_id)

    def transition(self, workflow_id: str, state: WorkflowState) -> Workflow:
        allowed = {
            WorkflowState.PENDING: {WorkflowState.RUNNING},
            WorkflowState.RUNNING: {
                WorkflowState.SUCCEEDED,
                WorkflowState.FAILED,
                WorkflowState.RUNNING,
            },
            WorkflowState.SUCCEEDED: set(),
            WorkflowState.FAILED: set(),
        }
        current = self.get(workflow_id)
        if state not in allowed[current.state]:
            raise ValueError(f"invalid transition {current.state.value} -> {state.value}")

        attempts = current.attempts + (1 if state is WorkflowState.RUNNING else 0)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                "UPDATE workflows SET state=?, attempts=? WHERE workflow_id=?",
                (state.value, attempts, workflow_id),
            )
        return self.get(workflow_id)

    def get(self, workflow_id: str) -> Workflow:
        with closing(sqlite3.connect(self.path)) as conn:
            row = conn.execute(
                "SELECT workflow_id, state, attempts FROM workflows WHERE workflow_id=?",
                (workflow_id,),
            ).fetchone()
        if row is None:
            raise KeyError(workflow_id)
        return Workflow(row[0], WorkflowState(row[1]), row[2])
