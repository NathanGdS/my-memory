"""Tests for secret sanitization and multi-agent cold-start bootstrap."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

from my_memory.bootstrap import bootstrap_vault
from my_memory.index import search_notes
from my_memory.profile_sync import END_MARKER, START_MARKER
from my_memory.sanitize import clean_prompt_text, sanitize_secrets


def test_sanitize_secrets_and_harness_tags() -> None:
    dirty = (
        "<system-reminder>Internal system hook output</system-reminder>\n"
        "Use key sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456 and "
        "token ghp_1234567890abcdefghijklmnopqrstuvwx with "
        "OPENAI_API_KEY=sk-proj-1234567890abcdefghijklmnop "
        "and https://admin:supersecret@db.internal.local:5432/app "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig"
    )
    cleaned = clean_prompt_text(dirty, max_chars=500)
    assert "Internal system hook output" not in cleaned
    assert "sk-ant-" not in cleaned
    assert "ghp_" not in cleaned
    assert "sk-proj-" not in cleaned
    assert "supersecret" not in cleaned
    assert "eyJhbGci" not in cleaned
    assert "[REDACTED" in cleaned


def test_sanitize_pem_private_key() -> None:
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA...\n-----END RSA PRIVATE KEY-----"
    assert sanitize_secrets(pem) == "[REDACTED_PRIVATE_KEY]"


def test_bootstrap_claude_and_codex_end_to_end_and_idempotency(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    vault = tmp_path / "vault"
    now = dt.datetime(2026, 12, 17, 18, 0, 0, tzinfo=dt.timezone.utc)

    # --- 1. Mock Claude Code environment ---
    claude_dir = fake_home / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "CLAUDE.md").write_text(
        "# Personal Rules\n- Always run pytest before finishing.\n\n"
        f"{START_MARKER}\nManaged block that must not be self-imported\n{END_MARKER}\n",
        encoding="utf-8",
    )

    proj_dir = claude_dir / "projects" / "D--Projetos-my-saas"
    mem_dir = proj_dir / "memory"
    mem_dir.mkdir(parents=True)

    # Index MEMORY.md + curated topic files
    (mem_dir / "MEMORY.md").write_text("- [Testing](feedback_testing.md)\n", encoding="utf-8")
    (mem_dir / "feedback_testing.md").write_text(
        "---\nname: Integration DB Rules\ntype: feedback\n---\nNever mock SQLite in FTS5 tests.\n",
        encoding="utf-8",
    )
    (mem_dir / "user_role.md").write_text(
        "---\nname: Developer Profile\ntype: user\n---\nSenior backend engineer focused on Python and Rust.\n",
        encoding="utf-8",
    )

    # Active recent session JSONL (contains a secret that MUST be redacted)
    sess_jsonl = proj_dir / "recent-session.jsonl"
    events = [
        {
            "type": "user",
            "cwd": "D:\\Projetos\\my-saas",
            "gitBranch": "feat/billing",
            "message": {
                "role": "user",
                "content": "<ide_opened_file>foo.py</ide_opened_file>Fix Stripe webhook retry bug using STRIPE_SECRET=whsec_live_1234567890abcdef",
            },
        },
        {
            "type": "assistant",
            "cwd": "D:\\Projetos\\my-saas",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "name": "Edit", "input": {"file_path": "D:\\Projetos\\my-saas\\src\\billing.py"}}
                ],
            },
        },
        {"type": "custom-title", "customTitle": "Stripe Webhook Retry Fix"},
    ]
    sess_jsonl.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    recent_ts = (now - dt.timedelta(days=2)).timestamp()
    os.utime(sess_jsonl, (recent_ts, recent_ts))

    # Stale session (30 days old -> must be ignored with days=14)
    stale_jsonl = proj_dir / "old-session.jsonl"
    stale_jsonl.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": "D:\\Projetos\\legacy-old-app",
                "message": {"role": "user", "content": "Ancient task from last month"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    old_ts = (now - dt.timedelta(days=30)).timestamp()
    os.utime(stale_jsonl, (old_ts, old_ts))

    # Worktree session inside my-saas/.claude/worktrees/... (must roll up into `my-saas`!)
    wt_dir = claude_dir / "projects" / "D--Projetos-my-saas--claude-worktrees-fix-webhook-a1b2c3"
    wt_dir.mkdir(parents=True)
    wt_jsonl = wt_dir / "wt.jsonl"
    wt_jsonl.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": "D:\\Projetos\\my-saas\\.claude\\worktrees\\fix-webhook-a1b2c3",
                "gitBranch": "worktree-fix-webhook",
                "message": {"role": "user", "content": "Verify webhook idempotency key"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(wt_jsonl, (recent_ts, recent_ts))

    # Scratch workspace (must be ignored as noise)
    scratch_dir = claude_dir / "projects" / "C--Users-AppData-scratch-workspaces-uuid"
    scratch_dir.mkdir(parents=True)
    scratch_jsonl = scratch_dir / "s.jsonl"
    scratch_jsonl.write_text(
        json.dumps(
            {
                "type": "user",
                "cwd": "C:\\Users\\Test\\AppData\\scratch-workspaces\\123",
                "message": {"role": "user", "content": "Scratch throwaway prompt"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # --- 2. Mock Codex environment ---
    codex_dir = fake_home / ".codex"
    codex_dir.mkdir(parents=True)
    (codex_dir / "AGENTS.md").write_text(
        "# Codex Rules\nPrefer concise diffs and explicit type hints.\n",
        encoding="utf-8",
    )

    state_db = codex_dir / "state_5.sqlite"
    conn = sqlite3.connect(str(state_db))
    with conn:
        conn.execute(
            """
            CREATE TABLE threads (
                id TEXT PRIMARY KEY,
                cwd TEXT,
                title TEXT,
                name TEXT,
                first_user_message TEXT,
                preview TEXT,
                git_branch TEXT,
                updated_at INTEGER,
                archived INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                "th-1",
                "D:\\Projetos\\my-saas",
                "Add rate limiter middleware",
                "",
                "Implement token bucket rate limiter on /api/webhooks",
                "",
                "feat/rate-limit",
                int((now - dt.timedelta(days=1)).timestamp()),
            ),
        )
    conn.close()

    mem_db = codex_dir / "memories_1.sqlite"
    conn2 = sqlite3.connect(str(mem_db))
    with conn2:
        conn2.execute(
            """
            CREATE TABLE stage1_outputs (
                thread_id TEXT,
                rollout_slug TEXT,
                rollout_summary TEXT,
                raw_memory TEXT,
                source_updated_at INTEGER
            )
            """
        )
        conn2.execute(
            "INSERT INTO stage1_outputs VALUES (?, ?, ?, ?, ?)",
            (
                "th-0",
                "postgres-connection-pooling",
                "Always cap asyncpg pool max_size=10 on serverless workers.",
                "",
                int(now.timestamp()),
            ),
        )
    conn2.close()

    # --- 2b. Mock Antigravity environment (~/.gemini/antigravity) ---
    ag_dir = fake_home / ".gemini" / "antigravity"
    ag_brain = ag_dir / "brain" / "conv-agy-1" / ".system_generated" / "logs"
    ag_brain.mkdir(parents=True)
    (ag_brain / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "USER_INPUT",
                        "content": "<USER_REQUEST>Build UI theme switcher with API_KEY=secret12345678</USER_REQUEST>",
                    }
                ),
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {
                                "name": "write_file",
                                "args": {"Path": "D:\\Projetos\\my-saas\\src\\theme.ts"},
                            }
                        ],
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    ag_db = ag_dir / "conversation_summaries.db"
    conn3 = sqlite3.connect(str(ag_db))
    with conn3:
        conn3.execute(
            """
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                title TEXT,
                preview TEXT,
                last_modified_time TEXT,
                workspace_uris TEXT,
                parent_conversation_id TEXT,
                nesting_depth INTEGER
            )
            """
        )
        conn3.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "conv-agy-1",
                "Antigravity Theme Switcher",
                "Implement dark/light theme toggle",
                (now - dt.timedelta(hours=6)).isoformat(),
                json.dumps(["file:///D:/Projetos/my-saas"]),
                "",
                0,
            ),
        )
        # Subagent conversation (nesting_depth=1 -> must be ignored)
        conn3.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "conv-agy-sub",
                "Subagent Research",
                "Internal subagent",
                now.isoformat(),
                json.dumps(["file:///D:/Projetos/sub-only"]),
                "conv-agy-1",
                1,
            ),
        )
    conn3.close()

    # Curated Antigravity Knowledge Item
    ki_dir = ag_dir / "knowledge" / "tauri-window-patterns" / "artifacts"
    ki_dir.mkdir(parents=True)
    (ki_dir / "overview.md").write_text(
        "# Tauri Window Patterns\nAlways disable transparent decorations flicker on Windows 11.\n",
        encoding="utf-8",
    )

    # --- 3. Dry run first ---
    dry = bootstrap_vault(vault, home_dir=fake_home, days=14, dry_run=True, now=now)
    assert dry.dry_run is True
    assert set(dry.detected_agents) == {"claude", "codex", "antigravity"}
    assert len(dry.imported_profile) == 3  # Claude CLAUDE.md + user_role.md + Codex AGENTS.md
    assert len(dry.imported_long) == 3     # Claude feedback + Codex stage1 + Antigravity KI
    assert len(dry.imported_short) == 1    # Claude + Codex + Antigravity all merged under `my-saas`!
    assert dry.imported_short[0].source_agent == "antigravity+claude+codex"
    assert not vault.exists()

    # --- 4. Real bootstrap run ---
    res = bootstrap_vault(vault, home_dir=fake_home, days=14, dry_run=False, auto_commit=False, now=now)
    assert len(res.imported_profile) == 3
    assert len(res.imported_long) == 3
    assert len(res.imported_short) == 1
    assert res.imported_short[0].project == "my-saas"

    # Verify secret was redacted on disk and self-managed block was stripped
    digest_file = vault / res.imported_short[0].path
    digest_text = digest_file.read_text(encoding="utf-8")
    assert "whsec_live_" not in digest_text
    assert "STRIPE_SECRET=[REDACTED]" in digest_text
    assert "src/billing.py" in digest_text
    assert "Stripe Webhook Retry Fix" in digest_text
    assert "Add rate limiter middleware" in digest_text  # Merged from Codex!
    assert "Antigravity Theme Switcher" in digest_text   # Merged from Antigravity!
    assert "src/theme.ts" in digest_text
    assert "secret12345678" not in digest_text
    assert not (vault / "projects" / "sub-only").exists()

    claude_prof_text = (vault / "profile/imported-claude-global-rules.md").read_text(encoding="utf-8")
    assert "Managed block that must not be self-imported" not in claude_prof_text
    assert "Always run pytest" in claude_prof_text

    # Verify stale & scratch sessions were NOT imported
    assert not (vault / "projects" / "legacy-old-app").exists()

    # Verify FTS5 index immediately finds bootstrapped knowledge
    fts_hits = search_notes(vault, "asyncpg serverless", reinforce=False)
    assert len(fts_hits) == 1
    assert fts_hits[0].tier == "long"

    fts_short = search_notes(vault, "token bucket rate limiter", project="my-saas", reinforce=False)
    assert len(fts_short) == 1
    assert fts_short[0].tier == "short"

    # --- 5. Idempotency: running bootstrap again skips already-imported items ---
    res2 = bootstrap_vault(vault, home_dir=fake_home, days=14, dry_run=False, auto_commit=False, now=now)
    assert len(res2.imported_profile) == 0
    assert len(res2.imported_long) == 0
    assert len(res2.imported_short) == 0
    assert res2.skipped_existing == 7
