"""Tests for memory consolidation, index.md regeneration, log.md, and git commit."""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

from my_memory.consolidate import consolidate_vault
from my_memory.index import search_notes
from my_memory.vault import create_note, init_vault, read_note


def _configure_git_identity(repo: Path) -> None:
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)


def test_consolidate_promote_archive_dry_run_and_commit(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=True)
    _configure_git_identity(vault)

    day1 = dt.date(2026, 12, 1)

    # 1. Hot note -> should promote to long/gotchas/
    hot = create_note(
        vault,
        title="SQLite WAL Lock",
        body="Sempre configurar busy_timeout=5000.",
        project="app",
        tier="short",
        kind="gotcha",
        ttl_days=7,
        today=day1,
    )
    for _ in range(3):
        read_note(vault, hot.path, reinforce=True, today=day1)

    # 2. Profile-tagged hot note -> should promote to profile/
    pref = create_note(
        vault,
        title="Sempre testar antes de concluir",
        body="Rodar pytest antes de dizer pronto.",
        project="app",
        tier="short",
        kind="rule",
        tags=["preferencia", "qa"],
        ttl_days=7,
        today=day1,
    )

    # 3. Expired cold note -> should move to archive/
    cold = create_note(
        vault,
        title="Tentativa temporaria debug",
        body="Log temporario descartavel.",
        project="app",
        tier="short",
        kind="note",
        ttl_days=3,
        today=day1,
    )

    # 4. Still-active short note -> should stay in short/
    fresh = create_note(
        vault,
        title="Investigacao atual",
        body="Ainda em andamento.",
        project="app",
        tier="short",
        kind="note",
        ttl_days=14,
        today=day1,
    )

    day10 = dt.date(2026, 12, 11)

    # Dry run first: nothing moves on disk
    dry = consolidate_vault(vault, project="app", dry_run=True, today=day10)
    assert dry.dry_run is True
    assert len(dry.promoted_to_long) == 1
    assert len(dry.promoted_to_profile) == 1
    assert len(dry.archived) == 1
    assert (vault / hot.path).exists()
    assert (vault / cold.path).exists()

    # Real run
    res = consolidate_vault(vault, project="app", dry_run=False, auto_commit=True, today=day10)
    assert res.dry_run is False
    assert len(res.promoted_to_long) == 1
    assert res.promoted_to_long[0].new_path == "projects/app/long/gotchas/sqlite-wal-lock.md"
    assert len(res.promoted_to_profile) == 1
    assert res.promoted_to_profile[0].new_path == "profile/sempre-testar-antes-de-concluir.md"
    assert len(res.archived) == 1
    assert res.archived[0].new_path.startswith("projects/app/archive/")
    assert (vault / fresh.path).exists()
    assert not (vault / hot.path).exists()
    assert not (vault / pref.path).exists()
    assert not (vault / cold.path).exists()

    # Verify index.md and log.md updated
    index_text = (vault / "index.md").read_text(encoding="utf-8")
    assert "SQLite WAL Lock" in index_text
    assert "Sempre testar antes de concluir" in index_text
    assert "Investigacao atual" in index_text

    log_text = (vault / "log.md").read_text(encoding="utf-8")
    assert "promote | SQLite WAL Lock" in log_text
    assert "promote-profile | Sempre testar antes de concluir" in log_text
    assert "archive | Tentativa temporaria debug" in log_text

    # Verify FTS5 index reflects new paths and excludes archived by default
    hits_wal = search_notes(vault, "busy_timeout", project="app", reinforce=False)
    assert len(hits_wal) == 1
    assert hits_wal[0].tier == "long"

    hits_cold = search_notes(vault, "descartavel", project="app", reinforce=False)
    assert hits_cold == []
    hits_cold_arch = search_notes(vault, "descartavel", project="app", include_archive=True, reinforce=False)
    assert len(hits_cold_arch) == 1

    # Verify git commit succeeded without Co-Authored-By
    assert res.committed is True
    log_msg = subprocess.run(
        ["git", "log", "-1", "--pretty=%B"],
        cwd=vault,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "consolidate" in log_msg
    assert "Co-Authored-By" not in log_msg
