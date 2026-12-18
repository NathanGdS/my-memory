"""Tests for project overview cards, automatic Git activity capture, and enhanced briefings."""

from __future__ import annotations

import subprocess
from pathlib import Path

from my_memory.briefing import build_briefing
from my_memory.consolidate import consolidate_vault
from my_memory.handoff import write_handoff
from my_memory.hooks import format_session_start_output, run_session_end_hook
from my_memory.project_context import (
    capture_workspace_activity,
    ensure_project_overview,
    extract_repo_path,
    list_project_summaries,
)
from my_memory.vault import init_vault, read_note


def _init_sample_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    (repo_dir / "pyproject.toml").write_text(
        '[project]\nname = "demo-app"\ndescription = "Fast local memory CLI"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "feat: initial cli setup"], cwd=repo_dir, check=True, capture_output=True)


def test_ensure_overview_and_capture_activity_flow(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    repo = tmp_path / "demo-app"
    _init_sample_repo(repo)

    # 1. SessionStart auto-creates overview.md with repo path, stack, and description
    start_out = format_session_start_output(
        vault,
        agent="claude",
        payload={"cwd": str(repo)},
        explicit_project="demo-app",
    )
    ov_path = vault / "projects" / "demo-app" / "long" / "overview.md"
    assert ov_path.is_file()
    assert "Project Overview" in start_out
    assert "Fast local memory CLI" in start_out
    assert repo.resolve().as_posix() in start_out

    # 2. Modify a file and run SessionEnd -> captures recent-activity.md with commits + dirty tree
    (repo / "notes.txt").write_text("wip\n", encoding="utf-8")
    run_session_end_hook(vault, agent="claude", payload={"cwd": str(repo)}, explicit_project="demo-app")

    act_path = vault / "projects" / "demo-app" / "short" / "recent-activity.md"
    assert act_path.is_file()
    act_text = act_path.read_text(encoding="utf-8")
    assert "feat: initial cli setup" in act_text
    assert "notes.txt" in act_text

    # 3. Subsequent project briefing includes Overview + Recent Activity inline
    brief = build_briefing(vault, project="demo-app")
    assert "## Project Overview" in brief
    assert "## Recent Activity" in brief
    assert "feat: initial cli setup" in brief

    # 4. Global briefing (no project) includes Known Projects with repo path + summary
    write_handoff(vault, "demo-app", summary="Added overview.", next_steps="Add tests", from_agent="claude")
    global_brief = build_briefing(vault, project=None)
    assert "## Known Projects" in global_brief
    assert "**demo-app**" in global_brief
    assert repo.resolve().as_posix() in global_brief
    assert "[OPEN HANDOFF]" in global_brief


def test_recent_activity_is_never_promoted_to_long_during_consolidation(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    repo = tmp_path / "demo-app"
    _init_sample_repo(repo)

    act = capture_workspace_activity(vault, "demo-app", repo, agent="antigravity")
    assert act is not None
    # Reinforce 4 times (above PROMOTE_HITS_THRESHOLD=3)
    for _ in range(4):
        read_note(vault, act.path, reinforce=True)

    res = consolidate_vault(vault, auto_commit=False)
    assert len(res.promoted_to_long) == 0
    assert (vault / "projects" / "demo-app" / "short" / "recent-activity.md").is_file()


def test_overview_backfills_missing_repo_path_without_overwriting_body(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    init_vault(vault, git_init=False)
    repo = tmp_path / "custom-proj"
    repo.mkdir()

    ov_path = vault / "projects" / "custom-proj" / "long" / "overview.md"
    ov_path.parent.mkdir(parents=True)
    ov_path.write_text(
        "---\nid: overview-custom-proj\ntier: long\nkind: overview\nproject: custom-proj\n"
        "tags: [overview]\ncreated_at: '2026-12-18'\nlast_accessed: '2026-12-18'\n"
        "expires_at: null\nhits: 0\npinned: true\nsupersedes: null\n---\n\n"
        "# Custom Overview\n\nHand-written architecture notes.\n",
        encoding="utf-8",
    )

    updated = ensure_project_overview(vault, "custom-proj", workspace_path=repo)
    assert updated is not None
    assert extract_repo_path(updated.body) == repo.resolve().as_posix()
    assert "Hand-written architecture notes." in updated.body

    summaries = list_project_summaries(vault)
    assert len(summaries) == 1
    assert summaries[0].project == "custom-proj"
    assert summaries[0].repo_path == repo.resolve().as_posix()
