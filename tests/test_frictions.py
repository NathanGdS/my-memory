"""Tests for structured frustration learning, recurrence promotion, stack routing, and guardrails."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from pathlib import Path

import pytest

from my_memory.briefing import build_briefing
from my_memory.cli import main as cli_main
from my_memory.consolidate import consolidate_vault
from my_memory.dashboard import collect_telemetry, render_dashboard_html
from my_memory.frictions import list_frictions, record_friction
from my_memory.hooks import format_session_start_output
from my_memory.index import search_notes
from my_memory.mcp_server import build_mcp_server
from my_memory.models import parse_markdown_note
from my_memory.profile_sync import apply_profile_to_file
from my_memory.project_context import detect_workspace_metadata, ensure_project_overview
from my_memory.vault import init_vault


def test_record_friction_routes_by_category_and_writes_english_sections(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # Global-default category -> profile/frictions/
    res_auto = record_friction(
        vault,
        title="Never spend money without asking",
        category="autonomy",
        what_happened="Agent triggered a paid benchmark API call without asking.",
        root_cause="Assumed paid calls were pre-approved during exploration.",
        prevention="Never run paid tools, APIs, or paid models without explicit user approval.",
        project="proj-a",
        today=dt.date(2026, 12, 19),
    )
    assert res_auto.action == "created"
    assert res_auto.tier == "profile"
    assert res_auto.path.startswith("profile/frictions/")
    assert res_auto.pinned is True
    assert res_auto.recurrence == 1
    assert "autonomy" in res_auto.notice

    raw = (vault / res_auto.path).read_text(encoding="utf-8")
    assert "## Prevention Rule" in raw
    assert "## What Happened" in raw
    assert "## Root Cause" in raw
    assert "## Occurrences" in raw
    parsed = parse_markdown_note(raw, res_auto.path)
    assert parsed.kind == "friction"
    assert parsed.category == "autonomy"
    assert parsed.prevention == "Never run paid tools, APIs, or paid models without explicit user approval."
    assert parsed.seen_in_projects == ["proj-a"]

    # Tech category -> tech/<stack>/
    res_tech = record_friction(
        vault,
        title="Verify Roblox Studio APIs before emitting Luau",
        category="tech",
        what_happened="Generated deprecated Roblox Studio API calls.",
        root_cause="Relied on outdated API knowledge without checking workspace definitions.",
        prevention="Verify Roblox Studio Luau APIs against project modules before writing code.",
        project="nebula-drift",
        stack=["Roblox", "Luau"],
        today=dt.date(2026, 12, 19),
    )
    assert res_tech.tier == "tech"
    assert res_tech.path.startswith("tech/roblox/")
    assert res_tech.stack == ["roblox", "luau"]

    # Project-default category -> projects/<proj>/long/frictions/
    res_plan = record_friction(
        vault,
        title="Show one screen before designing multiple",
        category="planning",
        what_happened="Generated six full screens before validating visual direction.",
        root_cause="Skipped incremental alignment step.",
        prevention="Validate one representative screen before designing the remaining screens.",
        project="sps",
        today=dt.date(2026, 12, 19),
    )
    assert res_plan.tier == "long"
    assert res_plan.path.startswith("projects/sps/long/frictions/")


def test_record_friction_validates_inputs_and_sanitizes_secrets(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    with pytest.raises(ValueError, match="Invalid friction category"):
        record_friction(
            vault,
            title="Bad category",
            category="nonexistent",
            what_happened="x",
            root_cause="y",
            prevention="z",
        )

    with pytest.raises(ValueError, match="prevention"):
        record_friction(
            vault,
            title="Missing prevention",
            category="execution",
            what_happened="Forgot to test.",
            root_cause="Rushed.",
            prevention="   ",
        )

    res = record_friction(
        vault,
        title="Never log API keys",
        category="execution",
        what_happened="Printed key sk-1234567890abcdefghijklmnop in terminal.",
        root_cause="Dumped raw env var.",
        prevention="Redact secrets before printing diagnostics.",
        project="demo",
    )
    raw = (vault / res.path).read_text(encoding="utf-8")
    assert "sk-1234567890" not in raw
    assert "[REDACTED" in raw


def test_recurrence_reinforces_and_promotes_cross_project_to_global(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # 1st occurrence in project A -> long/frictions/
    first = record_friction(
        vault,
        title="Never add Co-Authored-By to git commits",
        category="workflow",
        what_happened="Added Co-Authored-By trailer to commit message.",
        root_cause="Default commit template included co-author trailer.",
        prevention="Never add Co-Authored-By trailers to git commit messages.",
        project="easy-index",
        today=dt.date(2026, 12, 18),
    )
    assert first.action == "created"
    assert first.tier == "long"
    assert first.recurrence == 1
    assert (vault / first.path).is_file()

    # Same project again -> reinforced in place, pinned
    second = record_friction(
        vault,
        title="Do not add Co-Authored-By trailer in commits",
        category="workflow",
        what_happened="Added Co-Authored-By again on fix commit.",
        root_cause="Repeated default commit behavior.",
        prevention="Never add Co-Authored-By trailers to git commit messages.",
        project="easy-index",
        today=dt.date(2026, 12, 19),
    )
    assert second.action == "reinforced"
    assert second.path == first.path
    assert second.recurrence == 2
    assert second.pinned is True
    assert second.seen_in_projects == ["easy-index"]

    # Occurrence in a 2nd distinct project -> promoted automatically to profile/frictions/!
    third = record_friction(
        vault,
        title="Stop adding Co-Authored-By to git commits",
        category="workflow",
        what_happened="Added Co-Authored-By in mash-potato repo.",
        root_cause="Rule was only stored in easy-index.",
        prevention="Never add Co-Authored-By trailers to git commit messages.",
        project="mash-potato",
        today=dt.date(2026, 12, 20),
    )
    assert third.action == "promoted_to_global"
    assert third.tier == "profile"
    assert third.path.startswith("profile/frictions/")
    assert third.previous_path == first.path
    assert third.recurrence == 3
    assert third.seen_in_projects == ["easy-index", "mash-potato"]
    assert not (vault / first.path).exists()
    assert (vault / third.path).is_file()

    # Old path removed from SQLite FTS5, new path searchable
    hits = search_notes(vault, "Co-Authored-By", project="other-proj", reinforce=False)
    assert any(h.path == third.path for h in hits)
    assert all(h.path != first.path for h in hits)

    # Distinct category should NOT merge even with similar words
    other_cat = record_friction(
        vault,
        title="Never add Co-Authored-By in docs",
        category="communication",
        what_happened="Mentioned co-author in user reply.",
        root_cause="Verbose reply.",
        prevention="Do not mention co-author boilerplate in user replies.",
        project="mash-potato",
    )
    assert other_cat.action == "created"
    assert other_cat.path != third.path


def test_briefing_guardrails_stack_filtering_and_no_duplication(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # Workspace with Roblox + Python
    ws_roblox = tmp_path / "nebula-drift"
    ws_roblox.mkdir()
    (ws_roblox / "default.project.json").write_text('{"name": "nebula"}', encoding="utf-8")
    meta = detect_workspace_metadata(ws_roblox)
    assert "Roblox" in meta["stack"]
    ensure_project_overview(vault, "nebula-drift", workspace_path=ws_roblox)

    ws_py = tmp_path / "my-py-app"
    ws_py.mkdir()
    (ws_py / "pyproject.toml").write_text('name = "my-py-app"\n', encoding="utf-8")
    ensure_project_overview(vault, "my-py-app", workspace_path=ws_py)

    # Global friction
    record_friction(
        vault,
        title="Ask before paid tools",
        category="autonomy",
        what_happened="Ran paid tool.",
        root_cause="No confirmation.",
        prevention="Never run paid tools without explicit user confirmation.",
        project="nebula-drift",
    )
    # Roblox tech friction
    record_friction(
        vault,
        title="Check Roblox Studio APIs",
        category="tech",
        what_happened="Used deprecated Luau call.",
        root_cause="Guessed API.",
        prevention="Verify Roblox Luau APIs before writing scripts.",
        stack=["roblox", "luau"],
        project="nebula-drift",
    )
    # Project-specific friction for nebula-drift
    record_friction(
        vault,
        title="Keep nebula epics deadline-free",
        category="planning",
        what_happened="Added calendar dates to plan.",
        root_cause="Default roadmap template.",
        prevention="Structure plans as epics without artificial calendar deadlines.",
        project="nebula-drift",
    )

    # Briefing for nebula-drift includes global + roblox tech + project guardrail
    b_roblox = build_briefing(vault, project="nebula-drift")
    assert "## Guardrails (Learned from Frustrations)" in b_roblox
    assert "[autonomy]" in b_roblox
    assert "Never run paid tools without explicit user confirmation." in b_roblox
    assert "[tech/roblox]" in b_roblox
    assert "Verify Roblox Luau APIs before writing scripts." in b_roblox
    assert "[planning]" in b_roblox
    assert "Structure plans as epics without artificial calendar deadlines." in b_roblox
    # Must NOT duplicate friction notes in ## Profile (Global) or ## Long-term Memory
    assert b_roblox.count("Never run paid tools without explicit user confirmation.") == 1
    assert "Ask before paid tools" not in b_roblox.split("## Guardrails")[1].split("## Profile (Global)")[-1] if "## Profile (Global)" in b_roblox else True

    # Briefing for pure Python project gets global guardrail, NOT Roblox tech or nebula planning
    b_py = build_briefing(vault, project="my-py-app")
    assert "Never run paid tools without explicit user confirmation." in b_py
    assert "Verify Roblox Luau APIs before writing scripts." not in b_py
    assert "Structure plans as epics without artificial calendar deadlines." not in b_py


def test_mcp_cli_profile_sync_consolidate_and_dashboard_integration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # 1. MCP tool registration & invocation
    server = build_mcp_server(vault_override=vault)
    tools = asyncio.run(server.list_tools())
    tool_names = {t.name for t in tools}
    assert "memory_record_friction" in tool_names

    raw_mcp = asyncio.run(
        server.call_tool(
            "memory_record_friction",
            {
                "title": "Open HTML in Chrome directly",
                "category": "tooling",
                "what_happened": "Opened local HTML in controlled browser instead of Chrome.",
                "root_cause": "Used browser subagent for local HTML preview.",
                "prevention": "Open local HTML files directly in Google Chrome instead of browser control.",
                "project": "my-memory",
            },
        )
    )
    # Extract text from MCP call_tool return shape (CallToolResult, tuple, or list[TextContent])
    if hasattr(raw_mcp, "content"):
        content_blocks = raw_mcp.content
    elif isinstance(raw_mcp, tuple):
        content_blocks = raw_mcp[0]
    else:
        content_blocks = raw_mcp
    text_out = content_blocks[0].text if hasattr(content_blocks[0], "text") else str(content_blocks[0])
    payload = json.loads(text_out)
    assert payload["action"] == "created"
    assert payload["tier"] == "profile"
    assert payload["category"] == "tooling"

    # 2. CLI friction add & list
    rc = cli_main(
        [
            "friction",
            "add",
            "No em-dash overuse",
            "--vault",
            str(vault),
            "--category",
            "communication",
            "--what",
            "Overused em-dashes in copy.",
            "--cause",
            "Default prose habit.",
            "--prevention",
            "Avoid em-dashes in user-facing copy.",
            "--json",
        ]
    )
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["action"] == "created"
    assert cli_out["tier"] == "profile"

    rc_list = cli_main(["friction", "list", "--vault", str(vault), "--json"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 2

    # 3. Profile sync renders compact guardrails section
    claude_md = tmp_path / "CLAUDE.md"
    apply_profile_to_file(vault, claude_md)
    synced = claude_md.read_text(encoding="utf-8")
    assert "### Guardrails (Past Frustrations)" in synced
    assert "memory_record_friction" in synced
    assert "Avoid em-dashes in user-facing copy." in synced
    assert "## Occurrences" not in synced

    # 4. SessionStart hook includes English friction trigger
    hook_out = format_session_start_output(vault, agent="claude")
    assert "memory_record_friction" in hook_out
    assert "concise English" in hook_out

    # 5. Consolidate index.md handles tech tier cleanly
    record_friction(
        vault,
        title="PowerShell 5.1 command chaining",
        category="tech",
        what_happened="Used && in PowerShell 5.1.",
        root_cause="Assumed bash syntax.",
        prevention="Use ';' instead of '&&' in Windows PowerShell 5.1 commands.",
        stack=["powershell", "windows"],
    )
    consolidate_vault(vault, dry_run=False, auto_commit=False)
    index_txt = (vault / "index.md").read_text(encoding="utf-8")
    assert "## Tech Guardrails" in index_txt
    assert "PowerShell 5.1 command chaining" in index_txt

    # 6. Dashboard telemetry + HTML includes frictions section and tech tier
    telem = collect_telemetry(vault, home_dir=tmp_path)
    assert telem["summary"]["by_tier"]["tech"] == 1
    assert telem["frictions"]["total"] == 3
    assert telem["frictions"]["by_category"]["tooling"] == 1
    assert telem["frictions"]["by_category"]["communication"] == 1
    assert telem["frictions"]["by_category"]["tech"] == 1
    html = render_dashboard_html(telem)
    assert "Frustrations &amp; Guardrails" in html
    assert 'data-tier="tech"' in html

    # Direct helper check
    assert len(list_frictions(vault, category="tech")) == 1
