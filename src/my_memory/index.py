"""Derived SQLite FTS5 + WAL search index (disposable and rebuildable from Markdown)."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from my_memory.config import (
    REINFORCE_EXTEND_DAYS,
    SQLITE_BUSY_TIMEOUT_MS,
    index_db_path,
)
from my_memory.models import Note, parse_markdown_note, slugify
from my_memory.vault import list_note_files, reinforce_note_file

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notes (
    path          TEXT PRIMARY KEY,
    id            TEXT NOT NULL,
    title         TEXT NOT NULL,
    tier          TEXT NOT NULL,
    kind          TEXT NOT NULL,
    project       TEXT,
    tags          TEXT DEFAULT '',
    created_at    TEXT NOT NULL,
    last_accessed TEXT NOT NULL,
    expires_at    TEXT,
    hits          INTEGER DEFAULT 0,
    pinned        INTEGER DEFAULT 0,
    supersedes    TEXT,
    status        TEXT DEFAULT 'active',
    superseded_by TEXT,
    revoked_reason TEXT,
    revoked_at    TEXT,
    category      TEXT,
    recurrence    INTEGER DEFAULT 0,
    prevention    TEXT DEFAULT '',
    stack         TEXT DEFAULT '',
    body          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notes_tier ON notes(tier);
CREATE INDEX IF NOT EXISTS idx_notes_project ON notes(project);
CREATE INDEX IF NOT EXISTS idx_notes_expires ON notes(expires_at);

CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    title,
    tags,
    body,
    content='notes',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts(rowid, title, tags, body)
    VALUES (new.rowid, new.title, new.tags, new.body);
END;

CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, title, tags, body)
    VALUES ('delete', old.rowid, old.title, old.tags, old.body);
END;

CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts(notes_fts, rowid, title, tags, body)
    VALUES ('delete', old.rowid, old.title, old.tags, old.body);
    INSERT INTO notes_fts(rowid, title, tags, body)
    VALUES (new.rowid, new.title, new.tags, new.body);
END;
"""

_TOKEN_RE = re.compile(r"[^\s\"'`()\[\]{}:;,!?.=+/\\<>|@#$%^&*~-]+", re.UNICODE)


@dataclass
class SearchHit:
    """Single FTS5 search result."""

    path: str
    title: str
    tier: str
    kind: str
    project: str | None
    tags: list[str]
    hits: int
    expires_at: str | None
    pinned: bool
    score: float
    snippet: str


_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("status", "TEXT DEFAULT 'active'"),
    ("superseded_by", "TEXT"),
    ("revoked_reason", "TEXT"),
    ("revoked_at", "TEXT"),
    ("category", "TEXT"),
    ("recurrence", "INTEGER DEFAULT 0"),
    ("prevention", "TEXT DEFAULT ''"),
    ("stack", "TEXT DEFAULT ''"),
)


def _ensure_schema_columns(conn: sqlite3.Connection) -> None:
    existing = {str(row["name"]) for row in conn.execute("PRAGMA table_info(notes);").fetchall()}
    for col_name, col_def in _MIGRATION_COLUMNS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE notes ADD COLUMN {col_name} {col_def};")


def connect_index(vault_dir: Path) -> sqlite3.Connection:
    """Open (and initialize schema for) the SQLite FTS5 index in WAL mode."""
    db_file = index_db_path(vault_dir)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS};")
    conn.executescript(_SCHEMA_SQL)
    _ensure_schema_columns(conn)
    return conn


def _upsert_note_conn(conn: sqlite3.Connection, note: Note) -> None:
    tags_str = " ".join(note.tags)
    stack_str = " ".join(note.stack)
    conn.execute(
        """
        INSERT INTO notes (
            path, id, title, tier, kind, project, tags,
            created_at, last_accessed, expires_at, hits, pinned, supersedes,
            status, superseded_by, revoked_reason, revoked_at,
            category, recurrence, prevention, stack, body
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            id = excluded.id,
            title = excluded.title,
            tier = excluded.tier,
            kind = excluded.kind,
            project = excluded.project,
            tags = excluded.tags,
            created_at = excluded.created_at,
            last_accessed = excluded.last_accessed,
            expires_at = excluded.expires_at,
            hits = excluded.hits,
            pinned = excluded.pinned,
            supersedes = excluded.supersedes,
            status = excluded.status,
            superseded_by = excluded.superseded_by,
            revoked_reason = excluded.revoked_reason,
            revoked_at = excluded.revoked_at,
            category = excluded.category,
            recurrence = excluded.recurrence,
            prevention = excluded.prevention,
            stack = excluded.stack,
            body = excluded.body
        """,
        (
            note.path,
            note.id,
            note.title,
            note.tier,
            note.kind,
            note.project,
            tags_str,
            note.created_at,
            note.last_accessed,
            note.expires_at,
            int(note.hits),
            1 if note.pinned else 0,
            note.supersedes,
            note.status or "active",
            note.superseded_by,
            note.revoked_reason,
            note.revoked_at,
            note.category,
            int(note.recurrence),
            note.prevention or "",
            stack_str,
            note.body,
        ),
    )


def upsert_note(vault_dir: Path, note: Note) -> None:
    """Insert or update a single note in the SQLite FTS5 index."""
    conn = connect_index(vault_dir)
    try:
        with conn:
            _upsert_note_conn(conn, note)
    finally:
        conn.close()


def delete_note(vault_dir: Path, rel_path: str) -> None:
    """Remove a note from the SQLite FTS5 index by its vault-relative path."""
    conn = connect_index(vault_dir)
    try:
        with conn:
            conn.execute("DELETE FROM notes WHERE path = ?;", (rel_path,))
    finally:
        conn.close()


def reindex_vault(vault_dir: Path) -> int:
    """Rebuild the entire SQLite FTS5 index from Markdown files in vault_dir. Returns note count."""
    vault_resolved = vault_dir.resolve()
    files = list_note_files(vault_resolved)
    conn = connect_index(vault_resolved)
    try:
        with conn:
            conn.execute("DELETE FROM notes;")
            count = 0
            for file_path in files:
                rel_posix = file_path.relative_to(vault_resolved).as_posix()
                raw = file_path.read_text(encoding="utf-8")
                note = parse_markdown_note(raw, rel_posix)
                _upsert_note_conn(conn, note)
                count += 1
    finally:
        conn.close()
    db_file = index_db_path(vault_resolved)
    if db_file.is_file():
        try:
            db_file.touch()
        except OSError:
            pass
    return count


def build_fts_query(raw_query: str, *, mode: str = "and") -> str:
    """Safely convert a user/agent search string into an FTS5 MATCH expression."""
    tokens = _TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    quoted = [f'"{tok.replace(chr(34), "")}"' for tok in tokens]
    joiner = " OR " if mode == "or" else " "
    return joiner.join(quoted)


def _run_fts_query(
    conn: sqlite3.Connection,
    fts_expr: str,
    *,
    project: str | None,
    tier: str | None,
    include_archive: bool,
    limit: int,
) -> list[sqlite3.Row]:
    where_clauses = ["notes_fts MATCH ?"]
    params: list[object] = [fts_expr]

    if project:
        proj_slug = slugify(project, max_len=48)
        where_clauses.append("(n.project = ? OR n.tier IN ('profile', 'tech'))")
        params.append(proj_slug)

    if tier:
        where_clauses.append("n.tier = ?")
        params.append(tier.strip().lower())
    elif not include_archive:
        where_clauses.append("n.tier != 'archive'")
        where_clauses.append("COALESCE(n.status, 'active') = 'active'")

    where_sql = " AND ".join(where_clauses)
    sql = f"""
        SELECT
            n.path, n.title, n.tier, n.kind, n.project, n.tags,
            n.hits, n.expires_at, n.pinned,
            bm25(notes_fts, 3.0, 2.0, 1.0) AS score,
            snippet(notes_fts, 2, '[', ']', '...', 24) AS snippet
        FROM notes_fts
        JOIN notes n ON n.rowid = notes_fts.rowid
        WHERE {where_sql}
        ORDER BY score ASC, n.pinned DESC, n.hits DESC
        LIMIT ?
    """
    params.append(int(limit))
    return list(conn.execute(sql, params).fetchall())


def search_notes(
    vault_dir: Path,
    query: str,
    *,
    project: str | None = None,
    tier: str | None = None,
    include_archive: bool = False,
    limit: int = 5,
    reinforce: bool = True,
    extend_days: int = REINFORCE_EXTEND_DAYS,
    today: dt.date | None = None,
) -> list[SearchHit]:
    """Search notes via SQLite FTS5 (BM25) and reinforce hits/TTL on returned notes."""
    vault_resolved = vault_dir.resolve()
    if not index_db_path(vault_resolved).exists():
        reindex_vault(vault_resolved)

    fts_and = build_fts_query(query, mode="and")
    if not fts_and:
        return []

    conn = connect_index(vault_resolved)
    try:
        rows = _run_fts_query(
            conn,
            fts_and,
            project=project,
            tier=tier,
            include_archive=include_archive,
            limit=limit,
        )
        # Fallback to OR if multi-term AND returned nothing
        if not rows and " " in fts_and:
            fts_or = build_fts_query(query, mode="or")
            rows = _run_fts_query(
                conn,
                fts_or,
                project=project,
                tier=tier,
                include_archive=include_archive,
                limit=limit,
            )

        hits_out: list[SearchHit] = []
        updated_notes: list[Note] = []

        for row in rows:
            rel_posix = str(row["path"])
            note_hits = int(row["hits"])
            expires_at = row["expires_at"]
            tags_list = [t for t in str(row["tags"] or "").split() if t]

            if reinforce:
                file_path = vault_resolved / rel_posix
                if file_path.is_file():
                    raw = file_path.read_text(encoding="utf-8")
                    note = parse_markdown_note(raw, rel_posix)
                    reinforce_note_file(
                        vault_resolved,
                        note,
                        extend_days=extend_days,
                        today=today,
                    )
                    note_hits = note.hits
                    expires_at = note.expires_at
                    updated_notes.append(note)

            hits_out.append(
                SearchHit(
                    path=rel_posix,
                    title=str(row["title"]),
                    tier=str(row["tier"]),
                    kind=str(row["kind"]),
                    project=row["project"],
                    tags=tags_list,
                    hits=note_hits,
                    expires_at=expires_at,
                    pinned=bool(row["pinned"]),
                    score=float(row["score"]),
                    snippet=str(row["snippet"] or ""),
                )
            )

        if updated_notes:
            with conn:
                for note in updated_notes:
                    _upsert_note_conn(conn, note)

        return hits_out
    finally:
        conn.close()
