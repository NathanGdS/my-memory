"""Tests for vault initialization, note creation, reading, and reinforcement."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from my_memory.config import resolve_vault_dir
from my_memory.vault import create_note, init_vault, list_note_files, read_note


def test_resolve_vault_dir_uses_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MY_MEMORY_DIR", str(tmp_path / "custom-vault"))
    assert resolve_vault_dir() == (tmp_path / "custom-vault").resolve()


def test_init_vault_is_idempotent(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    first = init_vault(vault, git_init=False)
    assert (vault / "profile" / "workflow.md").is_file()
    assert (vault / "index.md").is_file()
    assert (vault / "log.md").is_file()
    assert (vault / ".gitignore").is_file()
    assert len(first["created"]) >= 6

    # Edit workflow.md and re-run init: must not overwrite user content
    wf = vault / "profile" / "workflow.md"
    wf.write_text("# Custom Workflow\n", encoding="utf-8")
    second = init_vault(vault, git_init=False)
    assert second["created"] == []
    assert wf.read_text(encoding="utf-8") == "# Custom Workflow\n"


def test_create_and_read_note_with_reinforcement(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    day1 = dt.date(2026, 12, 17)
    note = create_note(
        vault,
        title="Bug CORS FastAPI",
        body="Listar origens explicitamente.",
        project="api-backend",
        tier="short",
        kind="gotcha",
        tags=["fastapi", "#cors"],
        ttl_days=7,
        today=day1,
    )
    assert note.path == "projects/api-backend/short/2026-12-17-bug-cors-fastapi.md"
    assert note.expires_at == "2026-12-24"
    assert note.tags == ["fastapi", "cors"]
    assert note.hits == 0

    # Read 4 days later -> hits=1, expires_at extended to day5 + 7d = 2026-12-28
    day5 = dt.date(2026, 12, 21)
    loaded = read_note(vault, note.path, reinforce=True, today=day5)
    assert loaded.hits == 1
    assert loaded.last_accessed == "2026-12-21"
    assert loaded.expires_at == "2026-12-28"

    # Read again without reinforce -> stays at hits=1
    loaded_again = read_note(vault, note.path, reinforce=False)
    assert loaded_again.hits == 1


def test_read_note_blocks_path_traversal(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    outside = tmp_path / "secret.md"
    outside.write_text("top secret", encoding="utf-8")

    with pytest.raises(ValueError, match="escapes vault"):
        read_note(vault, "../secret.md")


def test_create_note_long_subfolders_and_collision(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    n1 = create_note(vault, title="Usar SQLite WAL", body="Seguro em paralelo.", project="mem", tier="long", kind="decision")
    n2 = create_note(vault, title="Usar SQLite WAL", body="Versão 2.", project="mem", tier="long", kind="decision")
    assert n1.path == "projects/mem/long/decisions/usar-sqlite-wal.md"
    assert n2.path == "projects/mem/long/decisions/usar-sqlite-wal-2.md"
    assert n1.expires_at is None

    # Profile templates (3) + 2 created notes = 5 notes
    assert len(list_note_files(vault)) == 5
