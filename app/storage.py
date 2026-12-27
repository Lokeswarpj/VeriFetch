"""Transactional SQLite store for immutable snapshots, slices, and TTL metadata."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.contract import SliceKind, WarningItem


@dataclass(frozen=True)
class StoredSlice:
    snapshot_id: str
    slice_id: str
    position: int
    kind: SliceKind
    title: str
    heading_path: str
    content: str
    tokens: int
    doc_date: str | None
    provenance: dict[str, Any]
    warnings: list[WarningItem]


@dataclass(frozen=True)
class StoredSnapshot:
    snapshot_id: str
    canonical_url: str
    requested_url: str
    account_scope_hash: str
    content_hash: str
    etag: str | None
    last_modified: str | None
    fetched_at: float
    doc_date: str | None
    title: str
    warnings: list[WarningItem]
    full_tokens: int
    status_code: int
    used_browser: bool
    slices: list[StoredSlice]


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL,
    requested_url TEXT NOT NULL,
    account_scope_hash TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    etag TEXT,
    last_modified TEXT,
    fetched_at REAL NOT NULL,
    doc_date TEXT,
    title TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    full_tokens INTEGER NOT NULL,
    status_code INTEGER NOT NULL,
    used_browser INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS slices (
    snapshot_id TEXT NOT NULL,
    slice_id TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    requested_url TEXT NOT NULL,
    account_scope_hash TEXT NOT NULL,
    position INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    heading_path TEXT NOT NULL,
    content TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    doc_date TEXT,
    provenance_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    PRIMARY KEY (slice_id, snapshot_id),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(snapshot_id)
);

CREATE TABLE IF NOT EXISTS url_latest (
    canonical_url TEXT NOT NULL,
    account_scope_hash TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    etag TEXT,
    last_modified TEXT,
    content_hash TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (canonical_url, account_scope_hash)
);

CREATE INDEX IF NOT EXISTS idx_slices_lookup
    ON slices (slice_id, canonical_url, account_scope_hash);
CREATE INDEX IF NOT EXISTS idx_slices_req_lookup
    ON slices (slice_id, requested_url, account_scope_hash);
CREATE INDEX IF NOT EXISTS idx_snapshots_url
    ON snapshots (canonical_url, account_scope_hash, fetched_at);

CREATE TABLE IF NOT EXISTS evidence_nodes (
    snapshot_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    granularity TEXT NOT NULL,
    parent_id TEXT,
    slice_id TEXT,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, node_id),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(snapshot_id)
);

CREATE TABLE IF NOT EXISTS evidence_edges (
    snapshot_id TEXT NOT NULL,
    edge_idx INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    origin TEXT NOT NULL,
    weight REAL NOT NULL,
    evidence_note TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, edge_idx),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(snapshot_id)
);

CREATE INDEX IF NOT EXISTS idx_ev_nodes_snap
    ON evidence_nodes (snapshot_id);
CREATE INDEX IF NOT EXISTS idx_ev_edges_snap
    ON evidence_edges (snapshot_id);
"""


def compute_snapshot_id(canonical_url: str, account_scope_hash: str, content_hash: str) -> str:
    material = f"{canonical_url}|{account_scope_hash}|{content_hash}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def compute_slice_id(snapshot_id: str, kind: SliceKind, position: int, content: str) -> str:
    """Deterministic opaque slice ID tied to immutable snapshot + coordinates + content hash."""
    kind_ch = {"section": "s", "table": "t", "chart": "c"}[kind]
    ch = hashlib.sha256(content.encode("utf-8")).hexdigest()[:6]
    return f"vf_{snapshot_id[:12]}_{kind_ch}{position:03d}_{ch}"


class SnapshotStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            self._conn = conn
        return self._conn

    def init_schema(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.executescript(_SCHEMA_SQL)
            conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get_latest_meta(self, canonical_url: str, account_scope_hash: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                """
                SELECT snapshot_id, etag, last_modified, content_hash, fetched_at
                FROM url_latest
                WHERE canonical_url = ? AND account_scope_hash = ?
                """,
                (canonical_url, account_scope_hash),
            ).fetchone()
            return dict(row) if row else None

    def get_snapshot(self, snapshot_id: str) -> StoredSnapshot | None:
        with self._lock:
            conn = self._get_conn()
            snap = conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
            if snap is None:
                return None
            rows = conn.execute(
                "SELECT * FROM slices WHERE snapshot_id = ? ORDER BY position ASC",
                (snapshot_id,),
            ).fetchall()
            slices = [self._row_to_slice(r) for r in rows]
            return StoredSnapshot(
                snapshot_id=snap["snapshot_id"],
                canonical_url=snap["canonical_url"],
                requested_url=snap["requested_url"],
                account_scope_hash=snap["account_scope_hash"],
                content_hash=snap["content_hash"],
                etag=snap["etag"],
                last_modified=snap["last_modified"],
                fetched_at=snap["fetched_at"],
                doc_date=snap["doc_date"],
                title=snap["title"],
                warnings=[WarningItem(**w) for w in json.loads(snap["warnings_json"])],
                full_tokens=snap["full_tokens"],
                status_code=snap["status_code"],
                used_browser=bool(snap["used_browser"]),
                slices=slices,
            )

    def save_snapshot(self, snapshot: StoredSnapshot) -> StoredSnapshot:
        """Persist snapshot immutably; update url_latest pointer without deleting old slices."""
        with self._lock:
            conn = self._get_conn()
            with conn:
                existing = conn.execute(
                    "SELECT snapshot_id FROM snapshots WHERE snapshot_id = ?",
                    (snapshot.snapshot_id,),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO snapshots (
                            snapshot_id, canonical_url, requested_url, account_scope_hash,
                            content_hash, etag, last_modified, fetched_at, doc_date, title,
                            warnings_json, full_tokens, status_code, used_browser
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            snapshot.snapshot_id,
                            snapshot.canonical_url,
                            snapshot.requested_url,
                            snapshot.account_scope_hash,
                            snapshot.content_hash,
                            snapshot.etag,
                            snapshot.last_modified,
                            snapshot.fetched_at,
                            snapshot.doc_date,
                            snapshot.title,
                            json.dumps([w.model_dump() for w in snapshot.warnings], ensure_ascii=False),
                            snapshot.full_tokens,
                            snapshot.status_code,
                            int(snapshot.used_browser),
                        ),
                    )
                    for sl in snapshot.slices:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO slices (
                                snapshot_id, slice_id, canonical_url, requested_url,
                                account_scope_hash, position, kind, title, heading_path,
                                content, tokens, doc_date, provenance_json, warnings_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                snapshot.snapshot_id,
                                sl.slice_id,
                                snapshot.canonical_url,
                                snapshot.requested_url,
                                snapshot.account_scope_hash,
                                sl.position,
                                sl.kind,
                                sl.title,
                                sl.heading_path,
                                sl.content,
                                sl.tokens,
                                sl.doc_date,
                                json.dumps(sl.provenance, ensure_ascii=False),
                                json.dumps([w.model_dump() for w in sl.warnings], ensure_ascii=False),
                            ),
                        )
                conn.execute(
                    """
                    INSERT INTO url_latest (
                        canonical_url, account_scope_hash, snapshot_id, etag, last_modified,
                        content_hash, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(canonical_url, account_scope_hash) DO UPDATE SET
                        snapshot_id = excluded.snapshot_id,
                        etag = COALESCE(excluded.etag, url_latest.etag),
                        last_modified = COALESCE(excluded.last_modified, url_latest.last_modified),
                        content_hash = excluded.content_hash,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        snapshot.canonical_url,
                        snapshot.account_scope_hash,
                        snapshot.snapshot_id,
                        snapshot.etag,
                        snapshot.last_modified,
                        snapshot.content_hash,
                        snapshot.fetched_at,
                    ),
                )
        return self.get_snapshot(snapshot.snapshot_id) or snapshot

    def touch_latest(self, canonical_url: str, account_scope_hash: str, etag: str | None, last_modified: str | None) -> None:
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute(
                    """
                    UPDATE url_latest
                    SET fetched_at = ?,
                        etag = COALESCE(?, etag),
                        last_modified = COALESCE(?, last_modified)
                    WHERE canonical_url = ? AND account_scope_hash = ?
                    """,
                    (time.time(), etag, last_modified, canonical_url, account_scope_hash),
                )

    def get_slice(
        self,
        canonical_url: str,
        requested_url: str,
        slice_id: str,
        account_scope_hash: str,
    ) -> StoredSlice | None:
        """Fetch an immutable slice strictly scoped to the same URL and account access policy.

        Public snapshots (account_scope_hash='') are readable with or without an account.
        Authenticated snapshots are readable ONLY with the exact matching account_scope_hash.
        """
        with self._lock:
            conn = self._get_conn()
            scopes = (account_scope_hash, "") if account_scope_hash else ("",)
            placeholders = ",".join("?" for _ in scopes)
            row = conn.execute(
                f"""
                SELECT * FROM slices
                WHERE slice_id = ?
                  AND (canonical_url = ? OR requested_url = ?)
                  AND account_scope_hash IN ({placeholders})
                ORDER BY CASE WHEN account_scope_hash = ? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (slice_id, canonical_url, requested_url, *scopes, account_scope_hash),
            ).fetchone()
            return self._row_to_slice(row) if row else None

    def save_evidence_graph(self, snapshot_id: str, nodes: list[Any], edges: list[Any]) -> None:
        """Persist AHER nodes and provenance-aware Evidence Graph edges alongside an immutable snapshot."""
        if not nodes:
            return
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO evidence_nodes (
                        snapshot_id, node_id, granularity, parent_id, slice_id, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            snapshot_id,
                            n.node_id,
                            n.granularity,
                            n.parent_id,
                            n.slice_id,
                            json.dumps(n.to_dict(), ensure_ascii=False),
                        )
                        for n in nodes
                    ],
                )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO evidence_edges (
                        snapshot_id, edge_idx, source_id, target_id, relation, origin, weight, evidence_note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            snapshot_id,
                            idx,
                            e.source_id,
                            e.target_id,
                            e.relation,
                            e.origin,
                            e.weight,
                            e.evidence_note,
                        )
                        for idx, e in enumerate(edges)
                    ],
                )

    def load_evidence_graph(self, snapshot_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Load persisted AHER nodes and Evidence Graph edges for a snapshot."""
        with self._lock:
            conn = self._get_conn()
            n_rows = conn.execute(
                "SELECT payload_json FROM evidence_nodes WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchall()
            e_rows = conn.execute(
                """
                SELECT source_id, target_id, relation, origin, weight, evidence_note
                FROM evidence_edges
                WHERE snapshot_id = ?
                ORDER BY edge_idx ASC
                """,
                (snapshot_id,),
            ).fetchall()
            nodes = [json.loads(r["payload_json"]) for r in n_rows]
            edges = [dict(r) for r in e_rows]
            return nodes, edges

    @staticmethod
    def _row_to_slice(row: sqlite3.Row) -> StoredSlice:
        return StoredSlice(
            snapshot_id=row["snapshot_id"],
            slice_id=row["slice_id"],
            position=row["position"],
            kind=row["kind"],
            title=row["title"],
            heading_path=row["heading_path"],
            content=row["content"],
            tokens=row["tokens"],
            doc_date=row["doc_date"],
            provenance=json.loads(row["provenance_json"]),
            warnings=[WarningItem(**w) for w in json.loads(row["warnings_json"])],
        )
