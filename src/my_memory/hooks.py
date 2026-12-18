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
from my_memory.vault import init_vault, list_note_files

HOOK_TRIGGER_REMINDER = (
    "\n## Mandatory Memory Triggers (`my-memory`)\n"
    "- If the user states a standing preference, workflow habit, correction, or says "
    "\"always do X\" / \"never do Y\" / \"remember that...\", **IMMEDIATELY** call `memory_save`:\n"
    "  - Global preference across projects -> `tier=\"profile\"`, `kind=\"rule\"`, `pinned=True`\n"
    "  - Project-specific rule or decision -> `tier=\"long\"`, `kind=\"rule\"` (or `\"decision\"`), `project=\"<project>\"`\n"
    "- When you solve a non-obvious bug or uncover an environment gotcha, call `memory_save` "
    "with `tier=\"short\"`, `kind=\"gotcha\"`.\n"
    "- Always persist durable rules via `my-memory` (`memory_save`) so Claude Code, Codex, and Antigravity share them.\n"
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


def _needs_consolidation(vault_dir: Path, *, today: dt.date | None = None) -> bool:
    """Fast (<5ms) check: True if any short/ note is ready to promote/archive or index.md is stale."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        return False

    today_str = (today or dt.date.today()).isoformat()
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        if "/short/" not in f"/{rel_posix}":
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

    proj = infer_project_from_payload(payload or {}, explicit_project=explicit_project)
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
    """Run debounced consolidation on SessionEnd / Stop and return valid agent hook stdout."""
    vault_resolved = vault_dir.resolve()
    try:
        if vault_resolved.exists() and (force or _needs_consolidation(vault_resolved)):
            proj = infer_project_from_payload(payload or {}, explicit_project=explicit_project)
            consolidate_vault(vault_resolved, project=proj, dry_run=False, auto_commit=True)
    except Exception:
        # Never block or crash an agent's Stop / SessionEnd lifecycle hook
        pass

    agent_norm = agent.strip().lower()
    if agent_norm == "antigravity":
        # Strict Antigravity StopHookResult contract ("continue" blocks stop; any other value allows stop)
        return json.dumps({"decision": "allow"})

    return "{}"
