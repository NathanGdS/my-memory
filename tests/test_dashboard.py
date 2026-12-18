"""Tests for telemetry collection, drift detection, HTML dashboard rendering, and live /api/sync server."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from my_memory.agents import setup_agents
from my_memory.cli import main
from my_memory.dashboard import (
    collect_telemetry,
    create_dashboard_server,
    perform_dashboard_sync,
    render_dashboard_html,
    write_dashboard_html,
)
from my_memory.handoff import write_handoff
from my_memory.index import reindex_vault
from my_memory.vault import create_note, init_vault, read_note


def _git_ident(repo: Path) -> None:
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)


def test_collect_telemetry_sync_timestamps_and_drift_detection(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "config").mkdir(parents=True)
    vault = tmp_path / "vault"

    init_vault(vault, git_init=True)
    _git_ident(vault)
    setup_agents(home_dir=fake_home, vault_dir=vault, agents=["all"])

    n_short = create_note(
        vault,
        title="FastAPI CORS Quirk",
        body="Never combine allow_origins=['*'] with credentials.",
        project="backend-api",
        tier="short",
        kind="gotcha",
        tags=["fastapi", "cors"],
        ttl_days=5,
    )
    read_note(vault, n_short.path, reinforce=True)
    read_note(vault, n_short.path, reinforce=True)

    create_note(
        vault,
        title="Use SQLite WAL",
        body="Enable WAL and busy_timeout=5000.",
        project="backend-api",
        tier="long",
        kind="decision",
    )
    write_handoff(
        vault,
        "backend-api",
        summary="Finished auth routes.",
        next_steps="Add rate limiting.",
        from_agent="claude",
    )
    reindex_vault(vault)

    t1 = collect_telemetry(vault, home_dir=fake_home)
    assert t1["summary"]["total_notes"] == 5  # 3 profile templates + 1 short + 1 long
    assert t1["summary"]["by_tier"]["profile"] == 3
    assert t1["summary"]["by_tier"]["short"] == 1
    assert t1["summary"]["by_tier"]["long"] == 1
    assert t1["summary"]["open_handoffs_count"] == 1
    assert t1["sync_matrix"]["index"]["exists"] is True
    assert t1["sync_matrix"]["index"]["wal_mode"] is True
    assert t1["sync_matrix"]["index"]["has_drift"] is False
    assert t1["sync_matrix"]["index"]["last_synced_at"] is not None

    agents_by_name = {a["agent"]: a for a in t1["sync_matrix"]["agents"]}
    assert agents_by_name["claude"]["mcp"]["configured"] is True
    assert agents_by_name["claude"]["mcp"]["last_synced_at"] is not None
    assert agents_by_name["claude"]["hooks"]["configured"] is True
    assert agents_by_name["claude"]["rules"]["configured"] is True
    assert agents_by_name["claude"]["rules"]["has_drift"] is False
    assert agents_by_name["codex"]["mcp"]["configured"] is True
    assert agents_by_name["antigravity"]["hooks"]["configured"] is True

    # Simulate index & CLAUDE.md synced 2 minutes ago, followed by a fresh Obsidian edit right now -> drift detected!
    past_ts = time.time() - 120
    db_file = vault / ".index" / "memory.sqlite"
    wal_file = vault / ".index" / "memory.sqlite-wal"
    os.utime(db_file, (past_ts, past_ts))
    if wal_file.exists():
        os.utime(wal_file, (past_ts, past_ts))
    claude_md = fake_home / ".claude" / "CLAUDE.md"
    os.utime(claude_md, (past_ts, past_ts))

    wf_file = vault / "profile" / "workflow.md"
    wf_file.write_text("# Updated in Obsidian\nAlways run linter.\n", encoding="utf-8")

    t2 = collect_telemetry(vault, home_dir=fake_home)
    assert t2["sync_matrix"]["index"]["has_drift"] is True
    assert {a["agent"]: a for a in t2["sync_matrix"]["agents"]}["claude"]["rules"]["has_drift"] is True

    # Running perform_dashboard_sync resolves both index drift and agent rules drift!
    sync_out = perform_dashboard_sync(vault, home_dir=fake_home)
    t3 = sync_out["telemetry"]
    assert t3["sync_matrix"]["index"]["has_drift"] is False
    assert {a["agent"]: a for a in t3["sync_matrix"]["agents"]}["claude"]["rules"]["has_drift"] is False
    assert t3["sync_matrix"]["git"]["last_commit_at"] is not None


def test_render_and_write_dashboard_html_static_cli(tmp_path: Path, capsys) -> None:
    fake_home = tmp_path / "home"
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    create_note(vault, title="Telemetry Test Note", body="Check dashboard HTML output.", project="demo")
    reindex_vault(vault)

    telemetry = collect_telemetry(vault, home_dir=fake_home)
    html = render_dashboard_html(telemetry, api_token="tok-123")
    assert "<!DOCTYPE html>" in html
    assert "Telemetry Test Note" in html
    assert "Sync Now" in html

    out_path = write_dashboard_html(vault, home_dir=fake_home)
    assert out_path == (vault / ".index" / "dashboard.html").resolve()
    assert out_path.is_file()

    # Verify CLI `my-memory dashboard --static --no-open --json`
    custom_out = tmp_path / "custom-dash.html"
    rc = main(["dashboard", "--vault", str(vault), "--static", "--no-open", "--output", str(custom_out), "--json"])
    assert rc == 0
    cli_res = json.loads(capsys.readouterr().out)
    assert Path(cli_res["html_path"]) == custom_out.resolve()
    assert custom_out.is_file()


def test_dashboard_http_server_and_sync_now_endpoint(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    setup_agents(home_dir=fake_home, vault_dir=vault, agents=["claude"])

    # Create a note with 3 hits so Sync Now promotes it to long/!
    hot = create_note(vault, title="Hot Gotcha", body="Promote me on sync.", project="web", tier="short", kind="gotcha")
    for _ in range(3):
        read_note(vault, hot.path, reinforce=True)

    server, base_url, token = create_dashboard_server(vault, host="127.0.0.1", port=0, home_dir=fake_home)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. GET / serves HTML
        with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
            assert resp.status == 200
            page = resp.read().decode("utf-8")
            assert "Hot Gotcha" in page

        # 2. POST /api/sync without token must return 403 Forbidden (CSRF protection)
        bad_req = urllib.request.Request(f"{base_url}/api/sync", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc_info.value.code == 403

        # 3. POST /api/sync with valid token promotes the hot note, reindexes, and returns updated telemetry
        good_req = urllib.request.Request(
            f"{base_url}/api/sync",
            data=b"{}",
            headers={"X-My-Memory-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(good_req, timeout=5) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["ok"] is True
            assert payload["telemetry"]["summary"]["by_tier"]["long"] == 1
            assert payload["telemetry"]["summary"]["by_tier"]["short"] == 0
    finally:
        server.shutdown()
        server.server_close()
