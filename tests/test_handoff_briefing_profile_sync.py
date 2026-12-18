"""Tests for handoff.md, briefing, profile apply, and git sync."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from my_memory.briefing import build_briefing
from my_memory.handoff import claim_handoff, read_handoff, write_handoff
from my_memory.index import search_notes, upsert_note
from my_memory.profile_sync import END_MARKER, START_MARKER, apply_profile_to_file
from my_memory.sync import sync_vault
from my_memory.vault import create_note, init_vault


def _git_ident(repo: Path) -> None:
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)


def test_handoff_lifecycle(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    empty = read_handoff(vault, "meu-app")
    assert empty.exists is False
    assert empty.status == "none"

    written = write_handoff(
        vault,
        "meu-app",
        summary="Implementamos Passo 1 e testes.",
        next_steps="1. Implementar MCP\n2. Rodar testes",
        from_agent="claude",
    )
    assert written.exists is True
    assert written.status == "open"
    assert written.from_agent == "claude"

    loaded = read_handoff(vault, "meu-app")
    assert loaded.status == "open"
    assert "Passo 1" in loaded.summary
    assert "Implementar MCP" in loaded.next_steps

    claimed = claim_handoff(vault, "meu-app", claimed_by="codex")
    assert claimed.status == "claimed"
    assert claimed.claimed_by == "codex"


def test_briefing_includes_profile_handoff_and_respects_budget(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    create_note(
        vault,
        title="Coding Style",
        body="Prefer TDD and SOLID principles.",
        tier="profile",
        kind="rule",
    )
    n = create_note(
        vault,
        title="Arquitetura SQLite",
        body="Usar WAL + FTS5.",
        project="demo",
        tier="long",
        kind="decision",
    )
    upsert_note(vault, n)
    write_handoff(vault, "demo", summary="Falta só MCP.", next_steps="Criar mcp_server.py", from_agent="antigravity")

    text = build_briefing(vault, project="demo", max_chars=2500)
    assert "Profile (Global)" in text
    assert "Coding Style" in text
    assert "Document your preferred language" not in text  # placeholder skipped
    assert "Open Handoff" in text
    assert "Falta só MCP." in text
    assert "Arquitetura SQLite" in text
    assert len(text) <= 2500

    tiny = build_briefing(vault, project="demo", max_chars=180)
    assert len(tiny) <= 180
    assert "[truncated]" in tiny


def test_profile_apply_skips_placeholders_and_deduplicates_existing_rules(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    create_note(
        vault,
        title="Global Rules",
        body="- Always test before saying DONE.\n- Never add Co-Authored-By in commits.\n",
        tier="profile",
        kind="profile",
    )
    create_note(
        vault,
        title="TDD Preference",
        body="Prefer Test-Driven Development for all new features.",
        tier="profile",
        kind="rule",
    )

    target = tmp_path / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True)
    target.write_text(
        "# Global Rules\n\n"
        "- Always test before saying DONE.\n"
        "- Never add Co-Authored-By in commits.\n",
        encoding="utf-8",
    )

    apply_profile_to_file(vault, target)
    content = target.read_text(encoding="utf-8")
    # Global Rules already exists outside markers -> must NOT be duplicated inside managed block
    assert content.count("Always test before saying DONE.") == 1
    # Unique profile rule MUST be included
    assert "Prefer Test-Driven Development" in content
    # Default placeholder templates MUST be skipped
    assert "Document your preferred language" not in content
    assert "Document your preferred languages" not in content


def test_profile_apply_is_idempotent_and_preserves_user_content(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    target = tmp_path / ".claude" / "CLAUDE.md"
    target.parent.mkdir(parents=True)
    target.write_text("# Minhas Regras Pessoais\n\nNão apagar esta linha.\n", encoding="utf-8")

    r1 = apply_profile_to_file(vault, target)
    assert r1["action"] == "appended"
    content1 = target.read_text(encoding="utf-8")
    assert "Não apagar esta linha." in content1
    assert START_MARKER in content1
    assert END_MARKER in content1

    r2 = apply_profile_to_file(vault, target)
    assert r2["action"] == "updated"
    content2 = target.read_text(encoding="utf-8")
    assert content2.count(START_MARKER) == 1
    assert "Não apagar esta linha." in content2


def test_sync_vault_between_two_machines_via_bare_remote(tmp_path: Path) -> None:
    remote_bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote_bare)], check=True, capture_output=True)

    # Machine A initializes vault and pushes
    vault_a = tmp_path / "pc-a"
    init_vault(vault_a, git_init=True)
    _git_ident(vault_a)
    subprocess.run(["git", "remote", "add", "origin", str(remote_bare)], cwd=vault_a, check=True)

    n_a = create_note(vault_a, title="Nota do PC A", body="Conteudo sincronizado A.", project="sync-test")
    upsert_note(vault_a, n_a)

    res_a = sync_vault(vault_a)
    assert res_a.pushed is True
    assert res_a.committed_local is True

    # Machine B clones and adds its own note, then syncs
    vault_b = tmp_path / "pc-b"
    subprocess.run(["git", "clone", str(remote_bare), str(vault_b)], check=True, capture_output=True)
    _git_ident(vault_b)
    n_b = create_note(vault_b, title="Nota do PC B", body="Conteudo sincronizado B.", project="sync-test")
    upsert_note(vault_b, n_b)
    res_b = sync_vault(vault_b)
    assert res_b.pushed is True

    # Machine A syncs again -> pulls PC B's note and reindexes FTS5!
    res_a2 = sync_vault(vault_a)
    assert res_a2.pulled is True
    hits = search_notes(vault_a, "sincronizado B", project="sync-test", reinforce=False)
    assert len(hits) == 1
    assert hits[0].title == "Nota do PC B"


def test_sync_without_remote_gives_helpful_error(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=True)
    with pytest.raises(RuntimeError, match="remote add origin"):
        sync_vault(vault)
