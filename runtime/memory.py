from __future__ import annotations

import hashlib
import importlib
import importlib.util
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from .domain import MemoryRecord


def escape_fts5_query(query: str) -> str:
    """Quote whitespace-delimited terms so untrusted input cannot inject FTS5 operators."""
    tokens = [token for token in query.split() if token]
    return " ".join('"' + token.replace('"', '""') + '"' for token in tokens)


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
        with closing(self._connect()) as conn, conn:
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
        filename = self.vault_path / f"{self._slug(record_id)}-{self._slug(record.source)}.md"
        temp = filename.with_suffix(".tmp")

        markdown = (
            f"# {record.source}\n\n"
            f"Source: {record.source}\n\n"
            f"Provenance: {record.provenance}\n\n"
            f"{record.content}\n"
        )
        temp.write_text(markdown, encoding="utf-8")
        temp.replace(filename)

        with closing(self._connect()) as conn, conn:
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
        safe_query = escape_fts5_query(query)
        if not safe_query:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT m.record_id, m.source, m.provenance, m.content
                FROM memory_fts f
                JOIN memory m ON m.record_id = f.record_id
                WHERE memory_fts MATCH ?
                LIMIT ?
                """,
                (safe_query, limit),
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


def _default_control_plane_migration() -> Path:
    spec = importlib.util.find_spec("sync_pipeline")
    if spec is not None and spec.submodule_search_locations:
        for location in spec.submodule_search_locations:
            candidate = Path(location) / "migrations" / "001_mvp_control_plane.sql"
            if candidate.exists():
                return candidate
    raise FileNotFoundError(
        "could not locate sync_pipeline/migrations/001_mvp_control_plane.sql; "
        "pass migration_sql_path or install badhusha-ai-os-memory"
    )


class ControlPlaneMemoryAdapter:
    """Optional adapter over badhusha-ai-os-memory's SQLite control plane.

    Keeps personal-ai-runtime free of mandatory cross-repo imports while
    enabling full schema-backed memory ingestion, claim storage, and
    contradiction checks when badhusha-ai-os-memory is installed or injected.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        migration_sql_path: str | Path | None = None,
        contradiction_finder: Callable[[list[Any], float], list[dict[str, Any]]] | None = None,
        claim_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        sql_path = Path(migration_sql_path) if migration_sql_path is not None else _default_control_plane_migration()
        migration_sql = sql_path.read_text(encoding="utf-8")
        with closing(self._connect()) as conn, conn:
            conn.executescript(migration_sql)
        self._contradiction_finder = contradiction_finder
        self._claim_factory = claim_factory

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def record_memory(
        self,
        *,
        record_id: str,
        canonical_id: str,
        scope: str,
        kind: str,
        sensitivity: str,
        status: str,
        content_hash: str,
        timestamp: str,
        source_id: str | None = None,
    ) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO memory_record (
                    id, canonical_id, scope, kind, sensitivity, status,
                    content_hash, source_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    canonical_id=excluded.canonical_id,
                    scope=excluded.scope,
                    kind=excluded.kind,
                    sensitivity=excluded.sensitivity,
                    status=excluded.status,
                    content_hash=excluded.content_hash,
                    source_id=excluded.source_id,
                    updated_at=excluded.updated_at
                """,
                (
                    record_id,
                    canonical_id,
                    scope,
                    kind,
                    sensitivity,
                    status,
                    content_hash,
                    source_id,
                    timestamp,
                    timestamp,
                ),
            )

    def get_memory(self, record_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM memory_record WHERE id = ?",
                (record_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def record_claim(
        self,
        *,
        claim_id: str,
        statement: str,
        scope: str = "global",
        status: str = "supported",
        confidence: float = 1.0,
        evidence_count: int = 0,
    ) -> str:
        content_hash = hashlib.sha256(f"{scope}\0{statement}".encode()).hexdigest()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO claim (
                    id, statement, scope, status, confidence, evidence_count, content_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    statement=excluded.statement,
                    scope=excluded.scope,
                    status=excluded.status,
                    confidence=excluded.confidence,
                    evidence_count=excluded.evidence_count,
                    content_hash=excluded.content_hash
                """,
                (claim_id, statement, scope, status, confidence, evidence_count, content_hash),
            )
        return content_hash

    def list_claims(self, *, scope: str | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            if scope is None:
                rows = conn.execute("SELECT * FROM claim ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM claim WHERE scope = ? ORDER BY id ASC",
                    (scope,),
                ).fetchall()
        return [dict(row) for row in rows]

    def detect_contradictions(
        self,
        *,
        scope: str | None = None,
        threshold: float = 0.30,
    ) -> list[dict[str, Any]]:
        finder = self._contradiction_finder
        claim_factory = self._claim_factory
        if finder is None or claim_factory is None:
            contradictions_mod = importlib.import_module("sync_pipeline.contradictions")
            finder = finder or contradictions_mod.find_contradictions
            claim_factory = claim_factory or contradictions_mod.Claim

        claims = [
            claim_factory(
                id=row["id"],
                statement=row["statement"],
                scope=row["scope"],
                status=row["status"],
            )
            for row in self.list_claims(scope=scope)
        ]
        return finder(claims, threshold=threshold)


class HybridMemoryAdapter:
    """Optional zero-mandatory-dep adapter over badhusha-ai-os-memory's HybridRetriever."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        retriever: Any | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if retriever is not None:
            self._retriever = retriever
        else:
            hybrid_mod = importlib.import_module("sync_pipeline.hybrid_retrieval")
            self._retriever = hybrid_mod.HybridRetriever(self.db_path)

    def upsert_document(self, record_id: str, content: str, **kwargs: Any) -> None:
        self._retriever.upsert_document(record_id, content, **kwargs)

    def upsert_embedding(self, record_id: str, model: str, vector: list[float], **kwargs: Any) -> None:
        self._retriever.upsert_embedding(record_id, model, vector, **kwargs)

    def search(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        return self._retriever.search(query, **kwargs)
