"""Tests for conflict resolution, note revocation/superseding, polarity protection, and lifecycle."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pytest

from my_memory.config import index_db_path
from my_memory.consolidate import regenerate_index_md
from my_memory.index import connect_index, reindex_vault, search_notes, upsert_note
from my_memory.models import Note, infer_location_metadata, parse_markdown_note
from my_memory.vault import create_note, init_vault


def test_note_status_and_revocation_frontmatter_roundtrip() -> None:
    active_note = Note(
        path="profile/rule.md",
        id="rule",
        title="Active Rule",
        tier="profile",
        kind="rule",
        created_at="2026-12-20",
        last_accessed="2026-12-20",
        pinned=True,
        body="Always run pytest.",
    )
    active_md = active_note.to_markdown()
    assert "status:" not in active_md
    assert "superseded_by:" not in active_md
    assert "revoked_reason:" not in active_md
    assert "revoked_at:" not in active_md

    parsed_active = parse_markdown_note(active_md, "profile/rule.md")
    assert parsed_active.status == "active"
    assert parsed_active.superseded_by is None
    assert parsed_active.revoked_reason is None
    assert parsed_active.revoked_at is None

    revoked_note = Note(
        path="archive/rule.md",
        id="rule",
        title="Old Rule",
        tier="archive",
        kind="rule",
        created_at="2026-12-20",
        last_accessed="2026-12-22",
        pinned=False,
        status="superseded",
        superseded_by="profile/new-rule.md",
        revoked_reason="User changed preference",
        revoked_at="2026-12-22",
        body="Never launch Studio.",
    )
    revoked_md = revoked_note.to_markdown()
    assert "status: superseded" in revoked_md
    assert "superseded_by: profile/new-rule.md" in revoked_md
    assert "revoked_reason: User changed preference" in revoked_md
    assert "revoked_at: '2026-12-22'" in revoked_md or "revoked_at: 2026-12-22" in revoked_md

    parsed_revoked = parse_markdown_note(revoked_md, "archive/rule.md")
    assert parsed_revoked.status == "superseded"
    assert parsed_revoked.superseded_by == "profile/new-rule.md"
    assert parsed_revoked.revoked_reason == "User changed preference"
    assert parsed_revoked.revoked_at == "2026-12-22"


def test_infer_location_metadata_recognizes_root_archive() -> None:
    assert infer_location_metadata("archive/old-global-rule.md") == ("archive", None)
    assert infer_location_metadata("projects/demo/archive/old-proj-rule.md") == ("archive", "demo")


def test_legacy_sqlite_index_migrates_status_columns_and_filters_inactive_notes(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # Create a legacy SQLite DB missing status, superseded_by, revoked_reason, revoked_at
    db_file = index_db_path(vault)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_conn = sqlite3.connect(str(db_file))
    legacy_conn.executescript(
        """
        CREATE TABLE notes (
            path TEXT PRIMARY KEY,
            id TEXT NOT NULL,
            title TEXT NOT NULL,
            tier TEXT NOT NULL,
            kind TEXT NOT NULL,
            project TEXT,
            tags TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            last_accessed TEXT NOT NULL,
            expires_at TEXT,
            hits INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            supersedes TEXT,
            category TEXT,
            recurrence INTEGER DEFAULT 0,
            prevention TEXT DEFAULT '',
            stack TEXT DEFAULT '',
            body TEXT NOT NULL
        );
        """
    )
    legacy_conn.commit()
    legacy_conn.close()

    # Re-open via connect_index -> must migrate without OperationalError
    conn = connect_index(vault)
    try:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(notes);").fetchall()}
        assert {"status", "superseded_by", "revoked_reason", "revoked_at"}.issubset(cols)
    finally:
        conn.close()

    # Insert an active note and a revoked note even if still in tier='long'
    active = create_note(
        vault,
        title="Active deploy policy",
        body="Allow automatic deploy to staging.",
        project="demo",
        tier="long",
        kind="rule",
    )
    revoked = create_note(
        vault,
        title="Revoked deploy policy",
        body="Never deploy automatically to staging.",
        project="demo",
        tier="long",
        kind="rule",
    )
    revoked.status = "revoked"
    revoked.revoked_reason = "Replaced"
    revoked.revoked_at = "2026-12-22"
    (vault / revoked.path).write_text(revoked.to_markdown(), encoding="utf-8")

    reindex_vault(vault)

    hits_active = search_notes(vault, "deploy staging", project="demo", include_archive=False, reinforce=False)
    assert [h.path for h in hits_active] == [active.path]

    hits_all = search_notes(vault, "deploy staging", project="demo", include_archive=True, reinforce=False)
    assert {h.path for h in hits_all} == {active.path, revoked.path}


def test_regenerate_index_md_keeps_root_archive_out_of_general_project(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    arch_dir = vault / "archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    archived = Note(
        path="archive/old-global.md",
        id="old-global",
        title="Old Global Rule",
        tier="archive",
        kind="rule",
        created_at="2026-12-20",
        last_accessed="2026-12-22",
        status="revoked",
        revoked_at="2026-12-22",
        body="Obsolete global rule.",
    )
    (vault / archived.path).write_text(archived.to_markdown(), encoding="utf-8")

    idx_path = regenerate_index_md(vault, today=dt.date(2026, 12, 22))
    idx_text = idx_path.read_text(encoding="utf-8")
    assert "### `_general`" not in idx_text
    assert "Old Global Rule" not in idx_text
    assert "1 archived" in idx_text.lower()


def test_forget_note_archives_project_and_global_notes_and_updates_index(tmp_path: Path) -> None:
    from my_memory.frictions import record_friction
    from my_memory.lifecycle import forget_note

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    proj_note = create_note(
        vault,
        title="Never deploy on Fridays",
        body="Never deploy production builds on Fridays without approval.",
        project="webapp",
        tier="long",
        kind="rule",
        pinned=True,
    )
    upsert_note(vault, proj_note)

    fric = record_friction(
        vault,
        title="Never launch Roblox Studio unprompted",
        category="autonomy",
        what_happened="Launched Studio without asking.",
        root_cause="Skipped confirmation.",
        prevention="Never launch Roblox Studio without Nathan's OK.",
        project="game",
    )

    # Archive project rule by path
    res_proj = forget_note(
        vault,
        proj_note.path,
        reason="User now allows Friday deploys",
        today=dt.date(2026, 12, 22),
    )
    assert res_proj.action == "archived"
    assert res_proj.status == "revoked"
    assert res_proj.purged is False
    assert res_proj.old_path == proj_note.path
    assert res_proj.new_path is not None
    assert res_proj.new_path.startswith("projects/webapp/archive/")
    assert not (vault / proj_note.path).exists()
    assert (vault / res_proj.new_path).is_file()

    archived_proj = parse_markdown_note((vault / res_proj.new_path).read_text(encoding="utf-8"), res_proj.new_path)
    assert archived_proj.tier == "archive"
    assert archived_proj.pinned is False
    assert archived_proj.status == "revoked"
    assert archived_proj.revoked_reason == "User now allows Friday deploys"
    assert archived_proj.revoked_at == "2026-12-22"

    # Hidden from active search, visible with include_archive=True
    assert search_notes(vault, "Fridays deploy", project="webapp", include_archive=False, reinforce=False) == []
    arch_hits = search_notes(vault, "Fridays deploy", project="webapp", include_archive=True, reinforce=False)
    assert [h.path for h in arch_hits] == [res_proj.new_path]

    # Archive global friction by note ID
    fric_id = Path(fric.path).stem
    res_fric = forget_note(
        vault,
        fric_id,
        reason="Authorized Studio launches",
        today=dt.date(2026, 12, 22),
    )
    assert res_fric.action == "archived"
    assert res_fric.new_path is not None
    assert res_fric.new_path.startswith("archive/")
    assert not (vault / fric.path).exists()
    assert (vault / res_fric.new_path).is_file()

    log_text = (vault / "log.md").read_text(encoding="utf-8")
    assert "revoke |" in log_text


def test_forget_note_purge_and_error_guards(tmp_path: Path) -> None:
    from my_memory.handoff import write_handoff
    from my_memory.lifecycle import forget_note

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    write_handoff(vault, "demo", summary="WIP", next_steps="Test", from_agent="antigravity")

    note = create_note(
        vault,
        title="Temporary secret rule",
        body="Delete this permanently later.",
        project="demo",
        tier="short",
        kind="rule",
    )
    upsert_note(vault, note)

    # Protected catalog/handoff and path traversal must be rejected
    with pytest.raises(ValueError):
        forget_note(vault, "../outside.md")
    with pytest.raises(ValueError):
        forget_note(vault, "index.md")
    with pytest.raises(ValueError):
        forget_note(vault, "log.md")
    with pytest.raises(ValueError):
        forget_note(vault, "projects/demo/handoff.md")
    with pytest.raises(FileNotFoundError):
        forget_note(vault, "projects/demo/long/does-not-exist.md")

    # Ambiguous note ID across two projects raises ValueError
    n1 = create_note(vault, title="Shared Rule", body="Rule A", project="alpha", tier="long", kind="rule")
    n2 = create_note(vault, title="Shared Rule", body="Rule B", project="beta", tier="long", kind="rule")
    upsert_note(vault, n1)
    upsert_note(vault, n2)
    with pytest.raises(ValueError, match="Ambiguous"):
        forget_note(vault, "shared-rule")

    # Archive once -> second archive without purge fails -> purge=True deletes permanently
    archived = forget_note(vault, note.path, reason="No longer needed")
    assert archived.new_path is not None
    with pytest.raises(ValueError, match="already archived"):
        forget_note(vault, archived.new_path)

    purged = forget_note(vault, archived.new_path, reason="Hard delete requested", purge=True)
    assert purged.action == "purged"
    assert purged.purged is True
    assert purged.new_path is None
    assert not (vault / archived.new_path).exists()
    assert search_notes(vault, "Temporary secret", project="demo", include_archive=True, reinforce=False) == []
    assert "purge |" in (vault / "log.md").read_text(encoding="utf-8")


def test_polarity_detection_handles_english_portuguese_and_negated_permissions() -> None:
    from my_memory.lifecycle import has_opposite_polarity

    # Clear opposite pairs (English & Portuguese)
    assert has_opposite_polarity(
        "Never launch Roblox Studio without permission.",
        "Allow launching Roblox Studio automatically.",
    )
    assert has_opposite_polarity(
        "Não apagar arquivos sem perguntar ao usuário.",
        "Autorizo apagar arquivos temporários automaticamente.",
    )
    assert has_opposite_polarity(
        "Avoid running migrations automatically.",
        "Always run migrations automatically before tests.",
    )

    # Negated permission MUST classify as prohibition, NOT permission (same polarity -> False)
    assert not has_opposite_polarity(
        "Do not allow launching Roblox Studio automatically.",
        "Never launch Roblox Studio without asking.",
    )
    assert not has_opposite_polarity(
        "Não pode deletar sem confirmação.",
        "Nunca delete arquivos sem perguntar.",
    )

    # Neutral / unrelated statements -> False
    assert not has_opposite_polarity(
        "Use pytest for Python unit tests.",
        "Use ruff for formatting Python files.",
    )


def test_find_possible_conflicts_surfaces_opposite_and_ignores_inactive_and_context_notes(tmp_path: Path) -> None:
    from my_memory.frictions import record_friction
    from my_memory.lifecycle import find_possible_conflicts, forget_note

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    fric = record_friction(
        vault,
        title="Never launch Roblox Studio without approval",
        category="autonomy",
        what_happened="Opened Studio directly.",
        root_cause="No user OK.",
        prevention="Never launch Roblox Studio without asking Nathan first.",
        project="game",
    )

    # Add overview.md and recent-activity.md containing similar words -> must be ignored
    ov_dir = vault / "projects" / "game" / "long"
    ov_dir.mkdir(parents=True, exist_ok=True)
    (ov_dir / "overview.md").write_text("# Game Overview\nRoblox Studio game project.\n", encoding="utf-8")
    act_dir = vault / "projects" / "game" / "short"
    act_dir.mkdir(parents=True, exist_ok=True)
    (act_dir / "recent-activity.md").write_text("# Recent Activity\nEdited Roblox Studio scripts.\n", encoding="utf-8")

    # Query with opposite authorization rule
    conflicts = find_possible_conflicts(
        vault,
        title="Authorize launching Roblox Studio",
        body="Nathan authorized launching Roblox Studio automatically during QA.",
        project="game",
    )
    assert len(conflicts) >= 1
    assert conflicts[0].path == fric.path
    assert conflicts[0].opposite_polarity is True
    assert all(not c.path.endswith(("overview.md", "recent-activity.md")) for c in conflicts)

    # Once forgotten (archived), it must no longer appear as a conflict
    forget_note(vault, fric.path, reason="Superseded")
    conflicts_after = find_possible_conflicts(
        vault,
        title="Authorize launching Roblox Studio",
        body="Nathan authorized launching Roblox Studio automatically during QA.",
        project="game",
    )
    assert all(c.path != fric.path for c in conflicts_after)


def test_record_friction_does_not_reinforce_opposite_polarity_and_reports_conflict(tmp_path: Path) -> None:
    from my_memory.frictions import list_frictions, record_friction

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    f1 = record_friction(
        vault,
        title="Roblox Studio launch policy",
        category="autonomy",
        what_happened="Launched Roblox Studio without asking.",
        root_cause="Skipped confirmation.",
        prevention="Never launch Roblox Studio without Nathan's permission.",
        project="game",
    )
    assert f1.action == "created"
    assert f1.recurrence == 1

    # Opposite directive in the same category with very similar topic tokens
    f2 = record_friction(
        vault,
        title="Roblox Studio launch policy",
        category="autonomy",
        what_happened="Paused to ask when user already authorized launching Roblox Studio.",
        root_cause="Old prohibition was outdated.",
        prevention="Allow launching Roblox Studio automatically for Nathan.",
        project="game",
    )
    assert f2.action == "created"
    assert f2.path != f1.path
    assert any(c.path == f1.path and c.opposite_polarity for c in f2.possible_conflicts)

    # Original friction must NOT have been reinforced
    old_note = parse_markdown_note((vault / f1.path).read_text(encoding="utf-8"), f1.path)
    assert old_note.recurrence == 1
    assert len(list_frictions(vault, category="autonomy")) == 2


def test_record_friction_supersedes_prevalidates_and_archives_old(tmp_path: Path) -> None:
    from my_memory.frictions import list_frictions, record_friction

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    f1 = record_friction(
        vault,
        title="Never run builds automatically",
        category="autonomy",
        what_happened="Ran build without asking.",
        root_cause="No confirmation.",
        prevention="Never run builds without explicit user permission.",
        project="app",
    )

    # Invalid supersedes fails BEFORE creating any new friction note
    with pytest.raises(FileNotFoundError):
        record_friction(
            vault,
            title="Always run builds automatically",
            category="autonomy",
            what_happened="Skipped build.",
            root_cause="Old rule.",
            prevention="Always run builds automatically after edits.",
            project="app",
            supersedes="profile/frictions/does-not-exist.md",
        )
    assert len(list_frictions(vault, category="autonomy")) == 1

    # Valid supersedes archives the old friction cleanly
    f2 = record_friction(
        vault,
        title="Always run builds automatically",
        category="autonomy",
        what_happened="Skipped build after user authorized it.",
        root_cause="Outdated prohibition.",
        prevention="Always run builds automatically after edits.",
        project="app",
        supersedes=f1.path,
    )
    assert f2.superseded_path is not None
    assert f2.superseded_path.startswith("archive/")
    assert not (vault / f1.path).exists()
    archived = parse_markdown_note((vault / f2.superseded_path).read_text(encoding="utf-8"), f2.superseded_path)
    assert archived.status == "superseded"
    assert archived.superseded_by == f2.path
    assert len(list_frictions(vault, category="autonomy")) == 1


def test_briefing_and_profile_sync_show_guardrail_paths_and_exclude_revoked(tmp_path: Path) -> None:
    from my_memory.briefing import build_briefing
    from my_memory.frictions import record_friction
    from my_memory.hooks import HOOK_TRIGGER_REMINDER
    from my_memory.lifecycle import forget_note
    from my_memory.profile_sync import render_profile_block

    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    f_keep = record_friction(
        vault,
        title="Ask before force push",
        category="autonomy",
        what_happened="Force pushed.",
        root_cause="No check.",
        prevention="Never force push without explicit confirmation.",
        project="demo",
    )
    f_revoke = record_friction(
        vault,
        title="Never open browser",
        category="autonomy",
        what_happened="Opened browser.",
        root_cause="No check.",
        prevention="Never open browser automatically.",
        project="demo",
    )
    forget_note(vault, f_revoke.path, reason="User authorized browser")

    # Also test a note whose file is still under profile/ but has status='revoked'
    stale_profile = create_note(
        vault,
        title="Revoked In Place",
        body="Old preference that was revoked.",
        tier="profile",
        kind="rule",
    )
    stale_profile.status = "revoked"
    (vault / stale_profile.path).write_text(stale_profile.to_markdown(), encoding="utf-8")

    briefing = build_briefing(vault, project="demo")
    assert f"(`{f_keep.path}`)" in briefing
    assert "Never open browser automatically" not in briefing
    assert "Revoked In Place" not in briefing

    profile_block = render_profile_block(vault)
    assert "Never force push" in profile_block
    assert "Never open browser automatically" not in profile_block
    assert "Revoked In Place" not in profile_block
    assert "memory_forget" in profile_block
    assert "supersedes" in profile_block
    assert "memory_forget" in HOOK_TRIGGER_REMINDER
    assert "supersedes" in HOOK_TRIGGER_REMINDER


def test_cli_forget_and_add_supersedes_with_prevalidation(tmp_path: Path, capsys) -> None:
    import json
    from my_memory.cli import main

    vault = tmp_path / "vault"
    assert main(["init", "--vault", str(vault), "--no-git", "--json"]) == 0
    capsys.readouterr()

    # Add initial prohibition rule
    rc = main(
        [
            "add",
            "Never delete temp logs without asking",
            "--vault",
            str(vault),
            "--project",
            "ops",
            "--tier",
            "long",
            "--kind",
            "rule",
            "--body",
            "Never delete temp logs without asking the user first.",
            "--json",
        ]
    )
    assert rc == 0
    old_data = json.loads(capsys.readouterr().out)
    old_path = old_data["path"]

    # Invalid --supersedes must fail cleanly and leave NO orphan file behind
    rc_bad = main(
        [
            "add",
            "Allow deleting temp logs",
            "--vault",
            str(vault),
            "--project",
            "ops",
            "--tier",
            "long",
            "--kind",
            "rule",
            "--body",
            "User authorized deleting temp logs automatically.",
            "--supersedes",
            "projects/ops/long/missing-rule.md",
            "--json",
        ]
    )
    assert rc_bad == 1
    capsys.readouterr()
    assert not (vault / "projects" / "ops" / "long" / "allow-deleting-temp-logs.md").exists()

    # Valid --supersedes archives the old rule and records superseded_note
    rc_ok = main(
        [
            "add",
            "Allow deleting temp logs",
            "--vault",
            str(vault),
            "--project",
            "ops",
            "--tier",
            "long",
            "--kind",
            "rule",
            "--body",
            "User authorized deleting temp logs automatically.",
            "--supersedes",
            old_path,
            "--json",
        ]
    )
    assert rc_ok == 0
    new_data = json.loads(capsys.readouterr().out)
    assert new_data["supersedes"] == old_path
    assert new_data["superseded_note"]["action"] == "archived"
    assert new_data["superseded_note"]["status"] == "superseded"
    assert not (vault / old_path).exists()

    # CLI forget (archive) then forget --purge (delete permanently)
    rc_forget = main(
        [
            "forget",
            new_data["path"],
            "--vault",
            str(vault),
            "--reason",
            "Rule no longer applies",
            "--json",
        ]
    )
    assert rc_forget == 0
    f_out = json.loads(capsys.readouterr().out)
    assert f_out["action"] == "archived"
    assert f_out["status"] == "revoked"
    assert f_out["new_path"].startswith("projects/ops/archive/")

    rc_purge = main(
        [
            "forget",
            f_out["new_path"],
            "--vault",
            str(vault),
            "--reason",
            "Permanent cleanup",
            "--purge",
            "--json",
        ]
    )
    assert rc_purge == 0
    p_out = json.loads(capsys.readouterr().out)
    assert p_out["action"] == "purged"
    assert p_out["purged"] is True
    assert not (vault / f_out["new_path"]).exists()


def test_mcp_stdio_conflict_resolution_and_forget_end_to_end(tmp_path: Path) -> None:
    import asyncio
    import json
    import os
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    vault = tmp_path / "mcp-lifecycle-vault"

    async def _run() -> None:
        env = dict(os.environ)
        env["MY_MEMORY_DIR"] = str(vault)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "my_memory.cli", "mcp"],
            env=env,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                # 1. Record a prohibition guardrail
                fric_res = await session.call_tool(
                    "memory_record_friction",
                    {
                        "title": "Never access staging database without asking",
                        "category": "autonomy",
                        "what_happened": "Queried staging database without permission.",
                        "root_cause": "Acted without asking user.",
                        "prevention": "Never access staging database without explicit user permission.",
                        "project": "backend",
                    },
                )
                fric = json.loads(fric_res.content[0].text)
                guardrail_path = fric["path"]

                # Briefing shows the guardrail WITH its path
                brief1 = (await session.call_tool("memory_briefing", {"project": "backend"})).content[0].text
                assert f"(`{guardrail_path}`)" in brief1

                # 2. User changes their mind -> save opposite rule without supersedes first
                save_res = await session.call_tool(
                    "memory_save",
                    {
                        "title": "Authorize staging database access",
                        "body": "User authorized accessing staging database automatically during debugging.",
                        "project": "backend",
                        "tier": "long",
                        "kind": "rule",
                    },
                )
                saved = json.loads(save_res.content[0].text)
                assert any(
                    c["path"] == guardrail_path and c["opposite_polarity"] is True
                    for c in saved["possible_conflicts"]
                )

                # 3. Agent resolves conflict via memory_forget
                forget_res = await session.call_tool(
                    "memory_forget",
                    {
                        "path": guardrail_path,
                        "reason": "User explicitly authorized staging database access.",
                    },
                )
                forgotten = json.loads(forget_res.content[0].text)
                assert forgotten["action"] == "archived"
                assert forgotten["status"] == "revoked"
                assert forgotten["new_path"].startswith("archive/")

                # Guardrail is now gone from briefing and default search
                brief2 = (await session.call_tool("memory_briefing", {"project": "backend"})).content[0].text
                assert guardrail_path not in brief2
                assert "Never access staging database" not in brief2

                # 4. One-step supersede via memory_save(supersedes=...)
                save_sup = await session.call_tool(
                    "memory_save",
                    {
                        "title": "Restrict staging database access to read-only",
                        "body": "Allow read-only staging database access; avoid write queries.",
                        "project": "backend",
                        "tier": "long",
                        "kind": "rule",
                        "supersedes": saved["path"],
                    },
                )
                sup_data = json.loads(save_sup.content[0].text)
                assert sup_data["supersedes"] == saved["path"]
                assert sup_data["superseded_note"]["status"] == "superseded"
                assert not (vault / saved["path"]).exists()

    asyncio.run(_run())
