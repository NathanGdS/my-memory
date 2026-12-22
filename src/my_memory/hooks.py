"""Lifecycle hook handlers (SessionStart briefing injection & SessionEnd/Stop auto-consolidation)."""

from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any

from my_memory.bootstrap import _project_slug_from_cwd, _uri_to_fs_path
from my_memory.briefing import DEFAULT_BRIEFING_MAX_CHARS, build_briefing
from my_memory.config import PROMOTE_HITS_THRESHOLD
from my_memory.consolidate import _has_profile_tag, consolidate_vault
from my_memory.models import parse_markdown_note
from my_memory.project_context import capture_workspace_activity, ensure_project_overview
from my_memory.vault import init_vault, list_note_files

HOOK_TRIGGER_REMINDER = (
    "\n## Mandatory Memory Triggers (`my-memory`)\n"
    "- Write all persisted memory notes, friction guardrails, and prevention rules in **concise English** to save tokens.\n"
    "- **Frustration Learning:** If the user shows frustration, impatience, rejects an output, repeats a correction, "
    "or points out an omission, wasted work, unwanted autonomous action, or bad style: fix the issue first, then "
    "**IMMEDIATELY** call `memory_record_friction(title, category, what_happened, root_cause, prevention, "
    "scope=\"auto\", project=..., stack=...)` (`category` in `planning|execution|autonomy|workflow|tooling|tech|"
    "communication|design|other`) without asking a questionnaire, and append 1 discreet line using the returned `notice`.\n"
    "- If the user states a standing preference, workflow habit, correction, or says "
    "\"always do X\" / \"never do Y\" / \"remember that...\", **IMMEDIATELY** call `memory_save`:\n"
    "  - Global preference across projects -> `tier=\"profile\"`, `kind=\"rule\"`, `pinned=True`\n"
    "  - Project-specific rule or decision -> `tier=\"long\"`, `kind=\"rule\"` (or `\"decision\"`), `project=\"<project>\"`\n"
    "- **Conflicting / Revoked Rules:** If the user reverses or revokes an earlier rule or guardrail, pass "
    "`supersedes=\"<old-path>\"` in `memory_save` / `memory_record_friction` or call `memory_forget(path, reason=...)` "
    "(use `purge=True` only if explicitly asked to delete permanently), and resolve any real contradiction listed in `possible_conflicts`.\n"
    "- When you solve a non-obvious bug or uncover an environment gotcha, call `memory_save` "
    "with `tier=\"short\"`, `kind=\"gotcha\"`.\n"
    "- After finishing a meaningful feature/fix or pausing unfinished work, call "
    "`memory_handoff(project, action=\"write\", summary=..., next_steps=..., from_agent=...)` "
    "so another agent can resume immediately.\n"
    "- Always persist durable rules via `my-memory` (`memory_save` / `memory_record_friction`) so Claude Code, Codex, and Antigravity share them.\n"
)

# Minimum interval (seconds) between automatic index-only consolidations on repeated Stop hooks
CONSOLIDATE_DEBOUNCE_SECONDS = 300


def parse_hook_stdin(raw_stdin: str | None = None) -> dict[str, Any]:
    """Safely parse JSON payload passed on stdin by Claude Code, Codex, or Antigravity."""
    if raw_stdin is None:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        try:
            raw_stdin = sys.stdin.read()
        except OSError:
            return {}
    raw_stdin = (raw_stdin or "").lstrip("\ufeff").strip()
    if not raw_stdin:
        return {}
    try:
        loaded = json.loads(raw_stdin)
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        return {}


def infer_project_from_payload(
    payload: dict[str, Any],
    *,
    explicit_project: str | None = None,
    fallback_cwd: Path | None = None,
    home_dir: Path | None = None,
) -> str | None:
    """Resolve the active project slug from hook payload (cwd or workspacePaths) or current directory."""
    if explicit_project and explicit_project.strip():
        return _project_slug_from_cwd(explicit_project.strip(), home=(home_dir or Path.home())) or explicit_project.strip()

    home = (home_dir or Path.home()).expanduser().resolve()

    # 1. Antigravity workspacePaths
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for raw_ws in ws_paths:
            if isinstance(raw_ws, str) and raw_ws.strip():
                fs_path = _uri_to_fs_path(raw_ws)
                slug = _project_slug_from_cwd(fs_path, home=home)
                if slug:
                    return slug

    # 2. Common cwd field (Claude Code, Codex, Antigravity)
    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val.strip():
        slug = _project_slug_from_cwd(_uri_to_fs_path(cwd_val), home=home)
        if slug:
            return slug

    # 3. Fallback directory if provided
    if fallback_cwd is not None:
        return _project_slug_from_cwd(str(fallback_cwd), home=home)

    return None


def _normalize_repo_root(raw_path: str) -> Path | None:
    """Resolve a workspace path and strip nested .claude/worktrees/<name> suffixes if present."""
    fs_str = _uri_to_fs_path(raw_path)
    if not fs_str:
        return None
    p = Path(fs_str).expanduser()
    parts_lower = [part.lower() for part in p.parts]
    for marker in (".claude", ".git"):
        if marker in parts_lower:
            idx = parts_lower.index(marker)
            if idx + 1 < len(parts_lower) and parts_lower[idx + 1] == "worktrees" and idx > 0:
                p = Path(*p.parts[:idx])
                break
    return p if p.is_dir() else None


def extract_workspace_path_from_payload(
    payload: dict[str, Any],
    *,
    fallback_cwd: Path | None = None,
) -> Path | None:
    """Extract an existing local workspace directory from hook payload (workspacePaths or cwd)."""
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for raw_ws in ws_paths:
            if isinstance(raw_ws, str) and raw_ws.strip():
                found = _normalize_repo_root(raw_ws)
                if found is not None:
                    return found

    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val.strip():
        found = _normalize_repo_root(cwd_val)
        if found is not None:
            return found

    if fallback_cwd is not None:
        return _normalize_repo_root(str(fallback_cwd))

    return None


def _needs_consolidation(vault_dir: Path, *, today: dt.date | None = None) -> bool:
    """Fast (<5ms) check: True if any short/ note is ready to promote/archive or index.md is stale."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        return False

    today_str = (today or dt.date.today()).isoformat()
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        if "/short/" not in f"/{rel_posix}" or fpath.name == "recent-activity.md":
            continue
        try:
            note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        except OSError:
            continue
        if note.tier != "short":
            continue
        if note.hits >= PROMOTE_HITS_THRESHOLD or note.kind in ("decision", "rule"):
            return True
        if _has_profile_tag(note) and (note.hits >= PROMOTE_HITS_THRESHOLD or note.pinned):
            return True
        if not note.pinned and note.expires_at and str(note.expires_at)[:10] < today_str:
            return True

    index_md = vault_resolved / "index.md"
    if not index_md.exists():
        return True
    try:
        age = time.time() - index_md.stat().st_mtime
        return age >= CONSOLIDATE_DEBOUNCE_SECONDS
    except OSError:
        return False


def format_session_start_output(
    vault_dir: Path,
    *,
    agent: str = "claude",
    payload: dict[str, Any] | None = None,
    explicit_project: str | None = None,
    max_chars: int = DEFAULT_BRIEFING_MAX_CHARS,
) -> str:
    """Build SessionStart hook stdout formatted for the target agent."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        init_vault(vault_resolved)

    hook_payload = payload or {}
    proj = infer_project_from_payload(hook_payload, explicit_project=explicit_project)
    ws_path = extract_workspace_path_from_payload(hook_payload)
    if proj and ws_path is not None:
        try:
            ensure_project_overview(vault_resolved, proj, workspace_path=ws_path)
        except Exception:
            pass

    briefing = build_briefing(vault_resolved, project=proj, max_chars=max_chars)
    combined = briefing.rstrip() + "\n" + HOOK_TRIGGER_REMINDER

    agent_norm = agent.strip().lower()
    if agent_norm == "antigravity":
        # Strict Antigravity protojson SessionStartHookResult contract
        return json.dumps(
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": combined,
                        }
                    }
                ]
            },
            ensure_ascii=False,
        )

    # Claude Code and Codex inject plain stdout text on SessionStart exit 0
    return combined


def run_session_end_hook(
    vault_dir: Path,
    *,
    agent: str = "claude",
    payload: dict[str, Any] | None = None,
    explicit_project: str | None = None,
    force: bool = False,
) -> str:
    """Capture workspace activity and run debounced consolidation on SessionEnd / Stop."""
    vault_resolved = vault_dir.resolve()
    hook_payload = payload or {}
    agent_norm = agent.strip().lower()
    try:
        if vault_resolved.exists():
            proj = infer_project_from_payload(hook_payload, explicit_project=explicit_project)
            ws_path = extract_workspace_path_from_payload(hook_payload)
            if proj and ws_path is not None:
                ensure_project_overview(vault_resolved, proj, workspace_path=ws_path)
                capture_workspace_activity(vault_resolved, proj, ws_path, agent=agent_norm or "agent")
            if force or _needs_consolidation(vault_resolved):
                consolidate_vault(vault_resolved, project=proj, dry_run=False, auto_commit=True)
    except Exception:
        # Never block or crash an agent's Stop / SessionEnd lifecycle hook
        pass

    if agent_norm == "antigravity":
        # Strict Antigravity StopHookResult contract ("continue" blocks stop; any other value allows stop)
        return json.dumps({"decision": "allow"})

    return "{}"
