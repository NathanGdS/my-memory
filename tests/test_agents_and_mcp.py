"""Tests for multi-agent setup and MCP stdio server (6 tools)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from my_memory.agents import setup_agents


def test_setup_agents_portable_configs_and_no_gemini(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    # Pre-populate existing Claude and Codex configs to verify preservation
    claude_json = fake_home / ".claude.json"
    claude_json.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")

    codex_toml = fake_home / ".codex" / "config.toml"
    codex_toml.parent.mkdir(parents=True)
    codex_toml.write_text('model = "gpt-5"\n', encoding="utf-8")

    results = setup_agents(home_dir=fake_home, agents=["all"])
    assert {r.agent: r.status for r in results} == {
        "claude": "configured",
        "codex": "configured",
        "antigravity": "configured",
    }

    # Verify Claude JSON preserved existing keys & has zero hardcoded paths
    c_data = json.loads(claude_json.read_text(encoding="utf-8"))
    assert c_data["theme"] == "dark"
    assert c_data["mcpServers"]["other"] == {"command": "x"}
    assert c_data["mcpServers"]["my-memory"] == {"command": "my-memory", "args": ["mcp"]}

    # Verify Codex TOML preserved existing keys & is idempotent on re-run
    t_text = codex_toml.read_text(encoding="utf-8")
    assert 'model = "gpt-5"' in t_text
    assert '[mcp_servers.my-memory]' in t_text
    assert 'command = "my-memory"' in t_text

    setup_agents(home_dir=fake_home, agents=["codex"])
    t_text2 = codex_toml.read_text(encoding="utf-8")
    assert t_text2.count("[mcp_servers.my-memory]") == 1

    # Verify Antigravity config created without touching .gemini/ when .gemini/antigravity doesn't exist
    ag_json = fake_home / ".antigravity" / "mcp_config.json"
    assert ag_json.is_file()
    ag_data = json.loads(ag_json.read_text(encoding="utf-8"))
    assert ag_data["mcpServers"]["my-memory"] == {"command": "my-memory", "args": ["mcp"]}
    assert not (fake_home / ".gemini").exists()

    # When native Antigravity app directory (~/.gemini/antigravity) exists, configure mcp_config.json there
    native_ag = fake_home / ".gemini" / "antigravity"
    native_ag.mkdir(parents=True)
    setup_agents(home_dir=fake_home, agents=["antigravity"])
    native_cfg = native_ag / "mcp_config.json"
    assert native_cfg.is_file()
    assert json.loads(native_cfg.read_text(encoding="utf-8"))["mcpServers"]["my-memory"] == {
        "command": "my-memory",
        "args": ["mcp"],
    }


def test_mcp_stdio_end_to_end_all_six_tools(tmp_path: Path) -> None:
    """Spawn the real `my-memory mcp` stdio process and exercise all 6 MCP tools."""
    vault = tmp_path / "mcp-vault"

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

                # 1. Verify all 8 tools are registered
                tools_resp = await session.list_tools()
                tool_names = {t.name for t in tools_resp.tools}
                assert tool_names == {
                    "memory_briefing",
                    "memory_search",
                    "memory_save",
                    "memory_read",
                    "memory_handoff",
                    "memory_consolidate",
                    "memory_record_friction",
                    "memory_forget",
                }

                # 2. memory_save
                save_res = await session.call_tool(
                    "memory_save",
                    {
                        "title": "Regra MCP stdio",
                        "body": "Nunca imprimir logs em stdout num servidor MCP stdio.",
                        "project": "mcp-proj",
                        "tier": "short",
                        "kind": "gotcha",
                        "tags": ["mcp", "stdio"],
                    },
                )
                saved = json.loads(save_res.content[0].text)
                note_path = saved["path"]
                assert note_path.startswith("projects/mcp-proj/short/")

                # 3. memory_search (hits -> 1)
                search_res = await session.call_tool(
                    "memory_search",
                    {"query": "stdout MCP", "project": "mcp-proj"},
                )
                hits = json.loads(search_res.content[0].text)
                assert len(hits) == 1
                assert hits[0]["path"] == note_path
                assert hits[0]["hits"] == 1

                # 4. memory_read (hits -> 2)
                read_res = await session.call_tool("memory_read", {"path": note_path})
                read_data = json.loads(read_res.content[0].text)
                assert read_data["hits"] == 2
                assert "Nunca imprimir logs" in read_data["body"]

                # 5. memory_handoff (write -> read -> claim)
                await session.call_tool(
                    "memory_handoff",
                    {
                        "project": "mcp-proj",
                        "action": "write",
                        "summary": "Servidor MCP pronto.",
                        "next_steps": "Testar no Claude Code.",
                        "from_agent": "antigravity",
                    },
                )
                h_read = await session.call_tool(
                    "memory_handoff",
                    {"project": "mcp-proj", "action": "read"},
                )
                h_data = json.loads(h_read.content[0].text)
                assert h_data["status"] == "open"
                assert "Servidor MCP pronto" in h_data["summary"]

                # 6. memory_briefing (includes open handoff + saved note)
                brief_res = await session.call_tool("memory_briefing", {"project": "mcp-proj"})
                brief_text = brief_res.content[0].text
                assert "Servidor MCP pronto." in brief_text
                assert "Regra MCP stdio" in brief_text

                # Claim handoff
                h_claim = await session.call_tool(
                    "memory_handoff",
                    {"project": "mcp-proj", "action": "claim", "from_agent": "claude"},
                )
                assert json.loads(h_claim.content[0].text)["status"] == "claimed"

                # 7. memory_consolidate (dry_run + real)
                # Read once more so hits == 3 -> eligible for promotion to long/gotchas/
                await session.call_tool("memory_read", {"path": note_path})
                cons_res = await session.call_tool(
                    "memory_consolidate",
                    {"project": "mcp-proj", "dry_run": False},
                )
                cons_data = json.loads(cons_res.content[0].text)
                assert len(cons_data["promoted_to_long"]) == 1
                assert cons_data["promoted_to_long"][0]["new_path"] == "projects/mcp-proj/long/gotchas/regra-mcp-stdio.md"

                # 8. memory_record_friction over real stdio
                fric_res = await session.call_tool(
                    "memory_record_friction",
                    {
                        "title": "Never log to stdout in MCP server",
                        "category": "tech",
                        "what_happened": "Printed debug line to stdout and broke JSON-RPC.",
                        "root_cause": "Used print() instead of stderr.",
                        "prevention": "Never write debug output to stdout in MCP stdio servers.",
                        "project": "mcp-proj",
                        "stack": ["mcp", "python"],
                    },
                )
                fric_data = json.loads(fric_res.content[0].text)
                assert fric_data["action"] == "created"
                assert fric_data["tier"] == "tech"
                assert fric_data["path"].startswith("tech/mcp/")

    asyncio.run(_run())


def test_mcp_tool_annotations_explicit_booleans(tmp_path: Path) -> None:
    """Every MCP tool must expose explicit boolean hints matching its actual handler behaviour."""
    vault = tmp_path / "mcp-annotations-vault"

    expected_annotations = {
        "memory_briefing": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "memory_search": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "memory_save": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "memory_read": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "memory_handoff": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "memory_consolidate": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "memory_record_friction": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "memory_forget": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    }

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
                tools_resp = await session.list_tools()

                actual = {}
                for tool in tools_resp.tools:
                    assert tool.annotations is not None, f"{tool.name} is missing annotations"
                    dumped = tool.annotations.model_dump(by_alias=True)
                    hints = {
                        key: dumped.get(key)
                        for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
                    }
                    for key, val in hints.items():
                        assert isinstance(val, bool), f"{tool.name}.{key} must be an explicit bool, got {val!r}"
                    actual[tool.name] = hints

                assert actual == expected_annotations

    asyncio.run(_run())
