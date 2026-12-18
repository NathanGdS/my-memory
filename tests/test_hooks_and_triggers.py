"""Tests for the 3 automatic memory triggers: rules/MCP instructions, SessionStart hook, and SessionEnd/Stop hook."""

from __future__ import annotations

import json
from pathlib import Path

from my_memory.agents import setup_agents
from my_memory.hooks import (
    _needs_consolidation,
    format_session_start_output,
    infer_project_from_payload,
    run_session_end_hook,
)
from my_memory.mcp_server import build_mcp_server
from my_memory.vault import create_note, init_vault, read_note


def test_setup_agents_installs_hooks_and_rules_idempotently(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)

    # Simulate Antigravity 2.0 global config dir (~/.gemini/config) + existing Claude settings
    ag_cfg_dir = fake_home / ".gemini" / "config"
    ag_cfg_dir.mkdir(parents=True)
    (ag_cfg_dir / "hooks.json").write_text(
        json.dumps({"custom-linter": {"PostToolUse": []}}),
        encoding="utf-8",
    )

    claude_dir = fake_home / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "model": "opus",
                "hooks": {
                    "SessionStart": [
                        {"matcher": "", "hooks": [{"type": "command", "command": "echo existing"}]}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (claude_dir / "CLAUDE.md").write_text("# User Rules\nKeep commits atomic.\n", encoding="utf-8")

    # Run setup_agents twice to verify idempotency
    setup_agents(home_dir=fake_home, vault_dir=vault, agents=["all"])
    results = setup_agents(home_dir=fake_home, vault_dir=vault, agents=["all"])
    assert len(results) == 3

    # 1. Claude settings.json preserved existing hook & model, and added SessionStart + SessionEnd once
    c_settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
    assert c_settings["model"] == "opus"
    assert len(c_settings["hooks"]["SessionStart"]) == 2  # existing + my-memory
    assert len(c_settings["hooks"]["SessionEnd"]) == 1

    # 2. Claude CLAUDE.md and Codex AGENTS.md received Mandatory Memory Triggers
    claude_md = (claude_dir / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Keep commits atomic." in claude_md
    assert "Mandatory Memory Triggers" in claude_md
    assert "always do X" in claude_md

    codex_md = (fake_home / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
    assert "Mandatory Memory Triggers" in codex_md

    # Codex hooks.json uses SessionStart + Stop
    codex_hooks = json.loads((fake_home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert len(codex_hooks["hooks"]["SessionStart"]) == 1
    assert len(codex_hooks["hooks"]["Stop"]) == 1

    # 3. Antigravity ~/.gemini/config/mcp_config.json & hooks.json (named-hook schema, NO GEMINI.md created!)
    assert (ag_cfg_dir / "mcp_config.json").is_file()
    ag_hooks = json.loads((ag_cfg_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "custom-linter" in ag_hooks
    assert "my-memory" in ag_hooks
    assert ag_hooks["my-memory"]["SessionStart"][0]["command"] == "my-memory hook session-start --agent antigravity"
    assert ag_hooks["my-memory"]["Stop"][0]["command"] == "my-memory hook session-end --agent antigravity"
    assert not (ag_cfg_dir / "GEMINI.md").exists()


def test_session_start_hook_contracts_for_all_agents(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    create_note(
        vault,
        title="Use pnpm in frontend",
        body="Always run pnpm, never npm.",
        project="my-app",
        tier="long",
        kind="rule",
    )

    # Antigravity contract: strict protojson {"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}
    ag_payload = {"workspacePaths": ["file:///D:/Projetos/my-app"], "hookEventName": "SessionStart"}
    assert infer_project_from_payload(ag_payload) == "my-app"

    ag_out = format_session_start_output(vault, agent="antigravity", payload=ag_payload)
    ag_json = json.loads(ag_out)
    assert list(ag_json.keys()) == ["injectSteps"]
    sys_msg = ag_json["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Use pnpm in frontend" in sys_msg
    assert "Mandatory Memory Triggers" in sys_msg

    # Claude / Codex contract: plain text stdout containing briefing + triggers
    cl_payload = {"cwd": "D:\\Projetos\\my-app\\.claude\\worktrees\\feat-x", "hook_event_name": "SessionStart"}
    assert infer_project_from_payload(cl_payload) == "my-app"
    cl_out = format_session_start_output(vault, agent="claude", payload=cl_payload)
    assert "Use pnpm in frontend" in cl_out
    assert "Mandatory Memory Triggers" in cl_out


def test_session_end_hook_auto_consolidates_and_debounces(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    # Touch index.md via initial consolidation so index.md is fresh
    run_session_end_hook(vault, agent="claude", force=True)
    assert _needs_consolidation(vault) is False

    # Create a short-term note and reinforce it 3 times -> triggers _needs_consolidation == True!
    note = create_note(
        vault,
        title="CORS Credentials Quirk",
        body="Never combine wildcard origins with allow_credentials=True.",
        project="api-svc",
        tier="short",
        kind="gotcha",
    )
    for _ in range(3):
        read_note(vault, note.path, reinforce=True)

    assert _needs_consolidation(vault) is True

    # Antigravity Stop hook runs consolidation and returns {"decision": "allow"}
    out = run_session_end_hook(
        vault,
        agent="antigravity",
        payload={"workspacePaths": ["file:///D:/Projetos/api-svc"]},
    )
    assert json.loads(out) == {"decision": "allow"}
    assert (vault / "projects/api-svc/long/gotchas/cors-credentials-quirk.md").is_file()
    assert not (vault / note.path).exists()
    assert _needs_consolidation(vault) is False


def test_mcp_instructions_include_immediate_save_triggers(tmp_path: Path) -> None:
    server = build_mcp_server(vault_override=tmp_path / "vault")
    assert "IMMEDIATELY call memory_save" in (server.instructions or "")
    assert "always do X" in (server.instructions or "")
