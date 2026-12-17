"""Tests for SQLite FTS5 WAL index, search, reinforcement, and reindex."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from my_memory.config import index_db_path
from my_memory.index import connect_index, reindex_vault, search_notes, upsert_note
from my_memory.vault import create_note, init_vault, read_note


def test_sqlite_wal_mode_enabled(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    conn = connect_index(vault)
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        conn.close()


def test_search_diacritics_and_reinforcement(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    day1 = dt.date(2026, 12, 17)
    note = create_note(
        vault,
        title="Configuração de Autenticação JWT",
        body="Refresh token precisa ser rotacionado em cada renovação.",
        project="backend",
        tier="short",
        kind="decision",
        tags=["auth", "jwt"],
        ttl_days=7,
        today=day1,
    )
    upsert_note(vault, note)

    # Search without accents should match Portuguese accented title/body
    day4 = dt.date(2026, 12, 20)
    hits = search_notes(vault, "autenticacao rotacionado", project="backend", today=day4)
    assert len(hits) == 1
    assert hits[0].path == note.path
    assert hits[0].hits == 1
    assert hits[0].expires_at == "2026-12-27"

    # Verify Markdown file on disk was also reinforced
    on_disk = read_note(vault, note.path, reinforce=False)
    assert on_disk.hits == 1
    assert on_disk.expires_at == "2026-12-27"


def test_search_excludes_archive_by_default_and_includes_profile(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    n_arch = create_note(
        vault,
        title="Antigo erro Redis",
        body="Timeout no pool de conexões Redis.",
        project="backend",
        tier="archive",
    )
    n_prof = create_note(
        vault,
        title="Regra Redis Local",
        body="Sempre usar Redis em porta isolada nos testes.",
        tier="profile",
    )
    reindex_vault(vault)

    default_hits = search_notes(vault, "Redis", project="backend", reinforce=False)
    paths_default = [h.path for h in default_hits]
    assert n_prof.path in paths_default
    assert n_arch.path not in paths_default

    all_hits = search_notes(vault, "Redis", project="backend", include_archive=True, reinforce=False)
    paths_all = [h.path for h in all_hits]
    assert n_arch.path in paths_all


def test_reindex_rebuilds_deleted_sqlite(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    n = create_note(vault, title="Docker Compose Gotcha", body="Usar host.docker.internal.", project="infra")
    upsert_note(vault, n)

    db_file = index_db_path(vault)
    assert db_file.exists()
    db_file.unlink()
    assert not db_file.exists()

    # Reindex from Markdown restores everything
    count = reindex_vault(vault)
    assert count == 4  # 3 profile templates + 1 created note
    hits = search_notes(vault, "host.docker.internal", reinforce=False)
    assert len(hits) == 1
    assert hits[0].path == n.path


def test_search_handles_special_fts_characters(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    n = create_note(vault, title="Erro HTTP 502", body="allow_credentials=True causou erro: 502", project="web")
    upsert_note(vault, n)

    # Should not raise sqlite3.OperationalError on punctuation/operators
    hits = search_notes(vault, 'allow_credentials=True "erro: 502" --test', reinforce=False)
    assert len(hits) == 1
    assert hits[0].path == n.path
