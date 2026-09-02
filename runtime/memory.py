from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

from .domain import MemoryRecord


class MemoryStore:
    def __init__(self, db_path: str | Path, vault_path: str | Path):
        self.db_path = Path(db_path)
        self.vault_path = Path(vault_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault_path.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory (
                    record_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    provenance TEXT NOT NULL,
                    content TEXT NOT NULL,
                    content_hash TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts
                USING fts5(record_id UNINDEXED, content)
                """
            )

    @staticmethod
    def _id(record: MemoryRecord) -> str:
        material = f"{record.source}\0{record.provenance}\0{record.content}".encode()
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _slug(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:60] or "memory"

    def put(self, record: MemoryRecord) -> str:
        record_id = record.record_id or self._id(record)
        content_hash = hashlib.sha256(record.content.encode()).hexdigest()
        filename = self.vault_path / f"{record_id}-{self._slug(record.source)}.md"
        temp = filename.with_suffix(".tmp")

        markdown = (
            f"# {record.source}\n\n"
            f"Source: {record.source}\n\n"
            f"Provenance: {record.provenance}\n\n"
            f"{record.content}\n"
        )
        temp.write_text(markdown, encoding="utf-8")
        temp.replace(filename)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memory(record_id, source, provenance, content, content_hash)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    source=excluded.source,
                    provenance=excluded.provenance,
                    content=excluded.content,
                    content_hash=excluded.content_hash
                """,
                (record_id, record.source, record.provenance, record.content, content_hash),
            )
            conn.execute("DELETE FROM memory_fts WHERE record_id = ?", (record_id,))
            conn.execute(
                "INSERT INTO memory_fts(record_id, content) VALUES (?, ?)",
                (record_id, record.content),
            )
        return record_id

    def search(self, query: str, limit: int = 10) -> list[MemoryRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.record_id, m.source, m.provenance, m.content
                FROM memory_fts f
                JOIN memory m ON m.record_id = f.record_id
                WHERE memory_fts MATCH ?
                LIMIT ?
                """,
                (query, limit),
            ).fetchall()
        return [
            MemoryRecord(
                record_id=row["record_id"],
                source=row["source"],
                provenance=row["provenance"],
                content=row["content"],
            )
            for row in rows
        ]
