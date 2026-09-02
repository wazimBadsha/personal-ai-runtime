from pathlib import Path

from runtime.domain import MemoryRecord
from runtime.memory import MemoryStore


def test_memory_is_persisted_to_sqlite_and_markdown(tmp_path: Path):
    store = MemoryStore(tmp_path / "memory.db", tmp_path / "vault")
    record_id = store.put(
        MemoryRecord(
            source="github",
            content="The orchestration brain is hosted.",
            provenance="issue:5567",
        )
    )

    assert len(record_id) == 64
    matches = store.search("orchestration")
    assert matches[0].content == "The orchestration brain is hosted."
    assert list((tmp_path / "vault").glob("*.md"))


def test_memory_update_is_idempotent(tmp_path: Path):
    store = MemoryStore(tmp_path / "memory.db", tmp_path / "vault")
    record = MemoryRecord("gmail", "hello", "message:1")
    first = store.put(record)
    second = store.put(record)
    assert first == second
    assert len(store.search("hello")) == 1
