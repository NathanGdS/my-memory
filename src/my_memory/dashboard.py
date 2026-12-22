"""Interactive HTML telemetry dashboard and local 1-click Sync Now server for my-memory."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from my_memory import __version__
from my_memory.agents import (
    MCP_SERVER_NAME,
    SUPPORTED_AGENTS,
    _CODEX_SECTION_RE,
    _config_path_for_agent,
    _detect_agent_installed,
    _is_my_memory_hook_group,
    _read_json_dict,
)
from my_memory.config import DEFAULT_PROJECT, PROMOTE_HITS_THRESHOLD, index_db_path
from my_memory.consolidate import _has_profile_tag, consolidate_vault
from my_memory.handoff import read_handoff
from my_memory.models import parse_markdown_note
from my_memory.profile_sync import START_MARKER, apply_profile_to_file
from my_memory.sanitize import sanitize_secrets
from my_memory.sync import sync_vault
from my_memory.vault import init_vault, list_note_files

_LOG_LINE_RE = re.compile(r"^##\s*\[([^\]]+)\]\s*([^|\n]+?)(?:\|\s*(.+))?$")


def _iso_from_ts(ts: float | None) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat()


def _file_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime if path.exists() else None
    except OSError:
        return None


def _run_git(vault_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=vault_dir,
        capture_output=True,
        text=True,
        check=False,
    )


def _strip_heading(body: str) -> str:
    lines = body.strip().splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _collect_index_sync(vault_dir: Path, note_mtimes: list[float]) -> dict[str, Any]:
    db_file = index_db_path(vault_dir)
    wal_file = Path(f"{db_file}-wal")
    exists = db_file.is_file()

    size_bytes = 0
    idx_mtime: float | None = None
    if exists:
        try:
            st = db_file.stat()
            size_bytes += st.st_size
            idx_mtime = st.st_mtime
            if wal_file.is_file():
                wst = wal_file.stat()
                size_bytes += wst.st_size
                if wst.st_mtime > idx_mtime:
                    idx_mtime = wst.st_mtime
        except OSError:
            pass

    wal_mode = False
    indexed_count = 0
    if exists:
        try:
            conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
            try:
                mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
                wal_mode = bool(mode_row and str(mode_row[0]).lower() == "wal")
                cnt_row = conn.execute("SELECT COUNT(*) FROM notes;").fetchone()
                indexed_count = int(cnt_row[0]) if cnt_row else 0
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    disk_count = len(note_mtimes)
    latest_note_ts = max(note_mtimes) if note_mtimes else None
    has_drift = (
        (not exists)
        or (indexed_count != disk_count)
        or (
            latest_note_ts is not None
            and idx_mtime is not None
            and latest_note_ts > idx_mtime + 2.0
        )
    )

    return {
        "exists": exists,
        "path": str(db_file),
        "size_bytes": size_bytes,
        "wal_mode": wal_mode,
        "indexed_count": indexed_count,
        "disk_note_count": disk_count,
        "last_synced_at": _iso_from_ts(idx_mtime),
        "latest_note_modified_at": _iso_from_ts(latest_note_ts),
        "has_drift": has_drift,
    }


def _collect_git_sync(vault_dir: Path) -> dict[str, Any]:
    git_dir = vault_dir / ".git"
    if not git_dir.exists():
        return {
            "is_repo": False,
            "branch": None,
            "last_commit_at": None,
            "last_commit_subject": None,
            "dirty_files_count": 0,
            "has_remote": False,
            "remote_url": None,
            "ahead_count": 0,
            "behind_count": 0,
            "last_remote_sync_at": None,
        }

    branch_res = _run_git(vault_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None

    log_res = _run_git(vault_dir, ["log", "-1", "--format=%cI|%s"])
    last_commit_at: str | None = None
    last_commit_subject: str | None = None
    if log_res.returncode == 0 and "|" in log_res.stdout:
        c_iso, c_subj = log_res.stdout.strip().split("|", 1)
        last_commit_at = c_iso.strip() or None
        last_commit_subject = c_subj.strip() or None

    status_res = _run_git(vault_dir, ["status", "--porcelain"])
    dirty_lines = [ln for ln in status_res.stdout.splitlines() if ln.strip()] if status_res.returncode == 0 else []

    rem_res = _run_git(vault_dir, ["remote", "get-url", "origin"])
    has_remote = rem_res.returncode == 0 and bool(rem_res.stdout.strip())
    remote_url = sanitize_secrets(rem_res.stdout.strip()) if has_remote else None

    ahead_count = 0
    behind_count = 0
    last_remote_sync_at: str | None = None
    if has_remote:
        fetch_head = git_dir / "FETCH_HEAD"
        if fetch_head.is_file():
            last_remote_sync_at = _iso_from_ts(_file_mtime(fetch_head))
        if branch:
            ab_res = _run_git(vault_dir, ["rev-list", "--left-right", "--count", f"HEAD...origin/{branch}"])
            if ab_res.returncode == 0:
                parts = ab_res.stdout.strip().split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    ahead_count = int(parts[0])
                    behind_count = int(parts[1])
            if last_remote_sync_at is None:
                ref_log = _run_git(vault_dir, ["log", "-1", "--format=%cI", f"origin/{branch}"])
                if ref_log.returncode == 0 and ref_log.stdout.strip():
                    last_remote_sync_at = ref_log.stdout.strip()

    return {
        "is_repo": True,
        "branch": branch,
        "last_commit_at": last_commit_at,
        "last_commit_subject": last_commit_subject,
        "dirty_files_count": len(dirty_lines),
        "has_remote": has_remote,
        "remote_url": remote_url,
        "ahead_count": ahead_count,
        "behind_count": behind_count,
        "last_remote_sync_at": last_remote_sync_at,
    }


def _collect_agents_sync(home: Path, latest_profile_ts: float | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for agent in SUPPORTED_AGENTS:
        installed = _detect_agent_installed(agent, home)
        cfg_path = _config_path_for_agent(agent, home)

        # 1. MCP check
        mcp_ok = False
        if cfg_path.is_file():
            try:
                if agent == "codex":
                    mcp_ok = bool(_CODEX_SECTION_RE.search(cfg_path.read_text(encoding="utf-8", errors="replace")))
                else:
                    d = _read_json_dict(cfg_path)
                    mcp_ok = isinstance(d.get("mcpServers"), dict) and MCP_SERVER_NAME in d["mcpServers"]
            except Exception:
                mcp_ok = False
        mcp_mtime = _file_mtime(cfg_path) if mcp_ok else None

        # 2. Hooks check
        if agent == "claude":
            hooks_path = home / ".claude" / "settings.json"
        elif agent == "codex":
            hooks_path = home / ".codex" / "hooks.json"
        else:
            hooks_path = cfg_path.parent / "hooks.json"

        hooks_ok = False
        if hooks_path.is_file():
            try:
                hd = _read_json_dict(hooks_path)
                if agent == "antigravity":
                    hooks_ok = isinstance(hd.get(MCP_SERVER_NAME), dict)
                else:
                    hmap = hd.get("hooks")
                    if isinstance(hmap, dict):
                        s_list = hmap.get("SessionStart")
                        hooks_ok = isinstance(s_list, list) and any(_is_my_memory_hook_group(x) for x in s_list)
            except Exception:
                hooks_ok = False
        hooks_mtime = _file_mtime(hooks_path) if hooks_ok else None

        # 3. Rules check
        rules_supported = agent in ("claude", "codex")
        rules_path: Path | None = None
        rules_ok = False
        rules_mtime: float | None = None
        rules_drift = False
        if agent == "claude":
            rules_path = home / ".claude" / "CLAUDE.md"
        elif agent == "codex":
            rules_path = home / ".codex" / "AGENTS.md"

        if rules_supported and rules_path is not None and rules_path.is_file():
            try:
                txt = rules_path.read_text(encoding="utf-8", errors="replace")
                rules_ok = START_MARKER in txt
            except OSError:
                rules_ok = False
            if rules_ok:
                rules_mtime = _file_mtime(rules_path)
                if latest_profile_ts is not None and rules_mtime is not None and latest_profile_ts > rules_mtime + 2.0:
                    rules_drift = True

        out.append(
            {
                "agent": agent,
                "installed": installed or mcp_ok or hooks_ok or rules_ok,
                "mcp": {
                    "configured": mcp_ok,
                    "path": str(cfg_path),
                    "last_synced_at": _iso_from_ts(mcp_mtime),
                },
                "hooks": {
                    "configured": hooks_ok,
                    "path": str(hooks_path),
                    "last_synced_at": _iso_from_ts(hooks_mtime),
                },
                "rules": {
                    "supported": rules_supported,
                    "configured": rules_ok,
                    "path": str(rules_path) if rules_path else None,
                    "last_synced_at": _iso_from_ts(rules_mtime),
                    "has_drift": rules_drift,
                },
            }
        )
    return out


def _parse_recent_logs(vault_dir: Path, limit: int = 25) -> list[dict[str, str]]:
    log_path = vault_dir / "log.md"
    if not log_path.is_file():
        return []
    entries: list[dict[str, str]] = []
    try:
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _LOG_LINE_RE.match(line.strip())
            if m:
                entries.append(
                    {
                        "date": m.group(1).strip(),
                        "action": m.group(2).strip(),
                        "detail": (m.group(3) or "").strip(),
                    }
                )
    except OSError:
        return []
    return list(reversed(entries[-limit:]))


def collect_telemetry(
    vault_dir: Path,
    *,
    home_dir: Path | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Collect full vault, index, Git, agent, project, and note telemetry."""
    vault_resolved = vault_dir.resolve()
    home = (home_dir or Path.home()).expanduser().resolve()
    ref_today = today or dt.date.today()

    note_files = list_note_files(vault_resolved)
    note_mtimes: list[float] = []
    profile_mtimes: list[float] = []

    by_tier: dict[str, int] = {"profile": 0, "tech": 0, "long": 0, "short": 0, "archive": 0}
    by_kind: dict[str, int] = {}
    frictions_by_category: dict[str, int] = {}
    friction_items: list[dict[str, Any]] = []
    total_hits = 0
    promotion_candidates_count = 0
    expiring_soon_count = 0

    notes_payload: list[dict[str, Any]] = []
    proj_acc: dict[str, dict[str, Any]] = {}

    for fpath in note_files:
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        mtime = _file_mtime(fpath) or 0.0
        note_mtimes.append(mtime)

        raw = fpath.read_text(encoding="utf-8", errors="replace")
        note = parse_markdown_note(raw, rel_posix)

        if note.tier == "profile":
            profile_mtimes.append(mtime)

        by_tier[note.tier] = by_tier.get(note.tier, 0) + 1
        by_kind[note.kind] = by_kind.get(note.kind, 0) + 1
        total_hits += note.hits

        days_until_expiry: int | None = None
        if note.tier == "short" and not note.pinned and note.expires_at:
            try:
                exp_date = dt.date.fromisoformat(str(note.expires_at)[:10])
                days_until_expiry = (exp_date - ref_today).days
                if days_until_expiry <= 3:
                    expiring_soon_count += 1
            except ValueError:
                days_until_expiry = None

        is_promo = note.tier == "short" and (
            note.hits >= PROMOTE_HITS_THRESHOLD
            or note.kind in ("decision", "rule")
            or (_has_profile_tag(note) and (note.hits >= PROMOTE_HITS_THRESHOLD or note.pinned))
        )
        if is_promo:
            promotion_candidates_count += 1

        preview_raw = " ".join(_strip_heading(note.body).split())
        preview = sanitize_secrets(preview_raw[:280] + ("..." if len(preview_raw) > 280 else ""))

        notes_payload.append(
            {
                "path": note.path,
                "id": note.id,
                "title": note.title,
                "tier": note.tier,
                "kind": note.kind,
                "project": note.project,
                "tags": note.tags,
                "created_at": note.created_at,
                "last_accessed": note.last_accessed,
                "expires_at": note.expires_at,
                "days_until_expiry": days_until_expiry,
                "hits": note.hits,
                "pinned": note.pinned,
                "category": note.category,
                "prevention": sanitize_secrets(note.prevention) if note.prevention else None,
                "recurrence": note.recurrence,
                "stack": note.stack,
                "seen_in_projects": note.seen_in_projects,
                "promotion_ready": is_promo,
                "modified_at": _iso_from_ts(mtime),
                "modified_ts": mtime,
                "preview": preview,
            }
        )

        if note.kind == "friction" and note.tier != "archive" and note.status == "active":
            cat_key = note.category or "other"
            frictions_by_category[cat_key] = frictions_by_category.get(cat_key, 0) + 1
            friction_items.append(
                {
                    "path": note.path,
                    "title": note.title,
                    "tier": note.tier,
                    "category": cat_key,
                    "prevention": sanitize_secrets(note.prevention or note.title),
                    "recurrence": max(1, int(note.recurrence or 1)),
                    "project": note.project,
                    "stack": note.stack,
                    "seen_in_projects": note.seen_in_projects,
                    "last_accessed": note.last_accessed,
                }
            )

        if note.tier not in ("profile", "tech") and not (note.tier == "archive" and not note.project):
            pname = note.project or DEFAULT_PROJECT
            pinfo = proj_acc.setdefault(
                pname,
                {
                    "name": pname,
                    "note_count": 0,
                    "tiers": {"long": 0, "short": 0, "archive": 0},
                    "total_hits": 0,
                    "max_mtime": 0.0,
                },
            )
            pinfo["note_count"] += 1
            pinfo["tiers"][note.tier] = pinfo["tiers"].get(note.tier, 0) + 1
            pinfo["total_hits"] += note.hits
            if mtime > pinfo["max_mtime"]:
                pinfo["max_mtime"] = mtime

    # Include projects that only have a handoff.md
    projects_dir = vault_resolved / "projects"
    if projects_dir.is_dir():
        for child in sorted(projects_dir.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                proj_acc.setdefault(
                    child.name,
                    {
                        "name": child.name,
                        "note_count": 0,
                        "tiers": {"long": 0, "short": 0, "archive": 0},
                        "total_hits": 0,
                        "max_mtime": 0.0,
                    },
                )

    open_handoffs_count = 0
    projects_payload: list[dict[str, Any]] = []
    for pname, pinfo in proj_acc.items():
        h = read_handoff(vault_resolved, pname)
        h_file = vault_resolved / h.path
        h_mtime = _file_mtime(h_file) or 0.0
        if h_mtime > pinfo["max_mtime"]:
            pinfo["max_mtime"] = h_mtime
        if h.exists and h.status == "open":
            open_handoffs_count += 1

        projects_payload.append(
            {
                "name": pname,
                "note_count": pinfo["note_count"],
                "tiers": pinfo["tiers"],
                "total_hits": pinfo["total_hits"],
                "last_activity_at": _iso_from_ts(pinfo["max_mtime"]) if pinfo["max_mtime"] > 0 else None,
                "last_activity_ts": pinfo["max_mtime"],
                "handoff": {
                    "exists": h.exists,
                    "status": h.status,
                    "from_agent": h.from_agent,
                    "claimed_by": h.claimed_by,
                    "updated_at": h.updated_at,
                    "summary": sanitize_secrets(h.summary[:220]),
                },
            }
        )

    projects_payload.sort(key=lambda p: (-p["note_count"], -p["last_activity_ts"], p["name"]))
    notes_payload.sort(key=lambda n: (-n["modified_ts"], n["path"]))
    friction_items.sort(key=lambda f: (-f["recurrence"], f["category"], f["path"]))
    for p in projects_payload:
        p.pop("last_activity_ts", None)
    for n in notes_payload:
        n.pop("modified_ts", None)

    latest_profile_ts = max(profile_mtimes) if profile_mtimes else None

    return {
        "version": __version__,
        "generated_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
        "vault_dir": str(vault_resolved),
        "promote_threshold": PROMOTE_HITS_THRESHOLD,
        "summary": {
            "total_notes": len(note_files),
            "by_tier": by_tier,
            "by_kind": by_kind,
            "total_hits": total_hits,
            "project_count": len(projects_payload),
            "open_handoffs_count": open_handoffs_count,
            "promotion_candidates_count": promotion_candidates_count,
            "expiring_soon_count": expiring_soon_count,
            "frictions_count": len(friction_items),
        },
        "frictions": {
            "total": len(friction_items),
            "recurrent_count": sum(1 for f in friction_items if f["recurrence"] >= 2),
            "promoted_count": sum(1 for f in friction_items if f["tier"] == "profile" and len(f["seen_in_projects"]) >= 2),
            "by_category": frictions_by_category,
            "items": friction_items,
        },
        "sync_matrix": {
            "index": _collect_index_sync(vault_resolved, note_mtimes),
            "git": _collect_git_sync(vault_resolved),
            "agents": _collect_agents_sync(home, latest_profile_ts),
        },
        "projects": projects_payload,
        "notes": notes_payload,
        "recent_logs": _parse_recent_logs(vault_resolved),
    }


def perform_dashboard_sync(
    vault_dir: Path,
    *,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute 1-click Sync Now: consolidate + reindex + sync global profile rules + optional Git remote sync."""
    vault_resolved = vault_dir.resolve()
    home = (home_dir or Path.home()).expanduser().resolve()
    if not vault_resolved.exists():
        init_vault(vault_resolved)

    cons = consolidate_vault(vault_resolved, dry_run=False, auto_commit=True)

    synced_rules: list[str] = []
    for candidate in (home / ".claude" / "CLAUDE.md", home / ".codex" / "AGENTS.md"):
        if candidate.is_file() or candidate.parent.is_dir():
            # Only touch existing agent dirs or files that already have our marker
            if candidate.is_file():
                txt = candidate.read_text(encoding="utf-8", errors="replace")
                if START_MARKER in txt:
                    apply_profile_to_file(vault_resolved, candidate)
                    synced_rules.append(str(candidate))

    remote_synced = False
    remote_error: str | None = None
    if (vault_resolved / ".git").exists():
        rem_check = _run_git(vault_resolved, ["remote", "get-url", "origin"])
        if rem_check.returncode == 0 and rem_check.stdout.strip():
            try:
                sync_vault(vault_resolved, remote="origin", auto_commit=True)
                remote_synced = True
            except RuntimeError as exc:
                remote_error = str(exc)

    telemetry = collect_telemetry(vault_resolved, home_dir=home)
    # Keep the static snapshot on disk fresh as well
    static_path = vault_resolved / ".index" / "dashboard.html"
    static_path.parent.mkdir(parents=True, exist_ok=True)
    static_path.write_text(render_dashboard_html(telemetry, api_token=None), encoding="utf-8")

    return {
        "ok": True,
        "consolidate": asdict(cons),
        "synced_rules": synced_rules,
        "remote_synced": remote_synced,
        "remote_error": remote_error,
        "telemetry": telemetry,
    }


_DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>my-memory &bull; Telemetry Dashboard</title>
  <style>
    :root {
      --bg-0: #090b10;
      --bg-1: #0f131c;
      --bg-2: #151b28;
      --bg-3: #1c2436;
      --border: rgba(255, 255, 255, 0.08);
      --border-strong: rgba(255, 255, 255, 0.16);
      --text-0: #f3f6fc;
      --text-1: #b8c2d8;
      --text-2: #7e8aa6;
      --blue: #60a5fa;
      --violet: #a78bfa;
      --emerald: #34d399;
      --amber: #fbbf24;
      --rose: #fb7185;
      --cyan: #22d3ee;
      --radius-sm: 10px;
      --radius-md: 15px;
      --radius-lg: 20px;
      --mono: 'JetBrains Mono', 'Cascadia Code', Consolas, monospace;
      --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      background:
        radial-gradient(900px 460px at 10% -5%, rgba(34, 211, 238, 0.12), transparent 60%),
        radial-gradient(820px 460px at 90% 0%, rgba(167, 139, 250, 0.11), transparent 60%),
        var(--bg-0);
      color: var(--text-0);
      font-family: var(--sans);
      line-height: 1.55;
      min-height: 100vh;
    }
    .topbar {
      position: sticky;
      top: 0;
      z-index: 100;
      backdrop-filter: blur(16px);
      background: rgba(9, 11, 16, 0.82);
      border-bottom: 1px solid var(--border);
    }
    .topbar-inner {
      max-width: 1260px;
      margin: 0 auto;
      padding: 14px 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand-dot {
      width: 11px;
      height: 11px;
      border-radius: 50%;
      background: linear-gradient(135deg, var(--cyan), var(--violet));
      box-shadow: 0 0 14px rgba(34, 211, 238, 0.75);
    }
    .brand-title { font-weight: 750; font-size: 1.02rem; letter-spacing: -0.02em; }
    .brand-sub { font-family: var(--mono); font-size: 0.75rem; color: var(--text-2); }
    .top-actions {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .snapshot-meta {
      font-family: var(--mono);
      font-size: 0.76rem;
      color: var(--text-1);
      background: var(--bg-2);
      border: 1px solid var(--border);
      padding: 6px 12px;
      border-radius: 999px;
    }
    .sync-btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 8px 16px;
      border-radius: 999px;
      border: 1px solid rgba(34, 211, 238, 0.45);
      background: linear-gradient(135deg, rgba(34, 211, 238, 0.2), rgba(96, 165, 250, 0.18));
      color: #fff;
      font-weight: 650;
      font-size: 0.85rem;
      cursor: pointer;
      transition: all 0.18s ease;
    }
    .sync-btn:hover:not(:disabled) {
      border-color: var(--cyan);
      box-shadow: 0 0 20px rgba(34, 211, 238, 0.28);
      transform: translateY(-1px);
    }
    .sync-btn:disabled { opacity: 0.6; cursor: wait; }
    .spin { display: inline-block; }
    .sync-btn.loading .spin { animation: rot 0.85s linear infinite; }
    @keyframes rot { to { transform: rotate(360deg); } }

    .container { max-width: 1260px; margin: 0 auto; padding: 28px 24px 80px; }
    .toast {
      display: none;
      margin-bottom: 18px;
      padding: 12px 16px;
      border-radius: var(--radius-sm);
      font-size: 0.86rem;
      border: 1px solid rgba(52, 211, 153, 0.4);
      background: rgba(52, 211, 153, 0.11);
      color: var(--text-0);
    }
    .toast.show { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
    .toast.warn { border-color: rgba(251, 191, 36, 0.45); background: rgba(251, 191, 36, 0.12); }

    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      margin-bottom: 28px;
    }
    .card {
      background: linear-gradient(180deg, rgba(255,255,255,0.03), rgba(255,255,255,0.01));
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      padding: 18px 20px;
    }
    .kpi-label {
      font-family: var(--mono);
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--text-2);
      margin-bottom: 6px;
    }
    .kpi-val {
      font-size: 1.9rem;
      font-weight: 800;
      letter-spacing: -0.03em;
      line-height: 1.1;
    }
    .kpi-sub { font-size: 0.8rem; color: var(--text-1); margin-top: 8px; }
    .tier-bar {
      display: flex;
      height: 7px;
      border-radius: 999px;
      overflow: hidden;
      background: var(--bg-3);
      margin-top: 10px;
      gap: 2px;
    }

    section { margin-top: 34px; }
    .sec-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      gap: 12px;
      margin-bottom: 14px;
      flex-wrap: wrap;
    }
    .sec-head h2 { font-size: 1.18rem; font-weight: 730; letter-spacing: -0.02em; }
    .sec-head span { font-size: 0.82rem; color: var(--text-2); }

    .sync-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
      gap: 14px;
    }
    .agents-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 14px;
      margin-top: 14px;
    }
    .row-kv {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      padding: 8px 0;
      border-bottom: 1px solid rgba(255,255,255,0.05);
      font-size: 0.84rem;
    }
    .row-kv:last-child { border-bottom: none; padding-bottom: 0; }
    .row-k { color: var(--text-1); display: flex; align-items: center; gap: 7px; }
    .row-v { font-family: var(--mono); font-size: 0.77rem; color: var(--text-0); text-align: right; }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-family: var(--mono);
      font-size: 0.7rem;
      font-weight: 600;
      padding: 2px 9px;
      border-radius: 999px;
    }
    .b-ok { background: rgba(52, 211, 153, 0.15); color: var(--emerald); }
    .b-warn { background: rgba(251, 191, 36, 0.16); color: var(--amber); }
    .b-err { background: rgba(251, 113, 133, 0.16); color: var(--rose); }
    .b-info { background: rgba(96, 165, 250, 0.15); color: var(--blue); }
    .b-violet { background: rgba(167, 139, 250, 0.15); color: var(--violet); }
    .b-cyan { background: rgba(34, 211, 238, 0.15); color: var(--cyan); }
    .b-muted { background: rgba(255,255,255,0.07); color: var(--text-2); }

    .two-col {
      display: grid;
      grid-template-columns: 1.25fr 1fr;
      gap: 16px;
    }
    @media (max-width: 940px) { .two-col { grid-template-columns: 1fr; } }

    .table-wrap {
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--bg-1);
      overflow-x: auto;
    }
    table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
    th, td { padding: 11px 14px; text-align: left; border-bottom: 1px solid var(--border); }
    th {
      background: var(--bg-2);
      font-family: var(--mono);
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-2);
    }
    tr:last-child td { border-bottom: none; }
    tr.clickable { cursor: pointer; transition: background 0.15s ease; }
    tr.clickable:hover { background: rgba(255,255,255,0.04); }

    .prog-track {
      width: 78px;
      height: 6px;
      background: var(--bg-3);
      border-radius: 999px;
      overflow: hidden;
      display: inline-block;
      vertical-align: middle;
      margin-right: 6px;
    }
    .prog-fill { height: 100%; border-radius: 999px; }

    .filters {
      display: flex;
      gap: 10px;
      margin-bottom: 14px;
      flex-wrap: wrap;
      align-items: center;
    }
    .search-in, .select-in {
      background: var(--bg-1);
      border: 1px solid var(--border-strong);
      color: var(--text-0);
      padding: 8px 13px;
      border-radius: var(--radius-sm);
      font-size: 0.86rem;
      font-family: var(--sans);
    }
    .search-in { flex: 1; min-width: 220px; }
    .pill-btn {
      background: var(--bg-2);
      border: 1px solid var(--border);
      color: var(--text-1);
      padding: 7px 13px;
      border-radius: 999px;
      font-size: 0.79rem;
      font-weight: 600;
      cursor: pointer;
    }
    .pill-btn.active {
      background: rgba(34, 211, 238, 0.16);
      border-color: var(--cyan);
      color: #fff;
    }
    .note-detail {
      display: none;
      background: #0b0e15;
      padding: 14px 18px;
      border-bottom: 1px solid var(--border);
      color: var(--text-1);
      font-size: 0.84rem;
    }
    .note-detail.open { display: block; }
    .log-list { max-height: 360px; overflow-y: auto; }
    .log-item {
      padding: 10px 14px;
      border-bottom: 1px solid var(--border);
      font-size: 0.82rem;
    }
    .log-item:last-child { border-bottom: none; }
    .mono { font-family: var(--mono); }
    .muted { color: var(--text-2); }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="brand-dot"></span>
        <div>
          <div class="brand-title">my-memory &bull; Telemetry Dashboard</div>
          <div class="brand-sub" id="vaultPathLabel"></div>
        </div>
      </div>
      <div class="top-actions">
        <span class="snapshot-meta" id="snapshotTimeLabel"></span>
        <button class="sync-btn" id="syncNowBtn" type="button">
          <span class="spin">&#x21bb;</span>
          <span id="syncBtnText">Sync Now</span>
        </button>
      </div>
    </div>
  </header>

  <main class="container">
    <div class="toast" id="toastBox">
      <span id="toastMsg"></span>
      <button class="pill-btn" type="button" onclick="document.getElementById('toastBox').classList.remove('show')">Dismiss</button>
    </div>

    <!-- KPI STRIP -->
    <div class="kpi-grid" id="kpiGrid"></div>

    <!-- 1. SYNC FRESHNESS MATRIX -->
    <section>
      <div class="sec-head">
        <h2>Sync Freshness Matrix</h2>
        <span>Exact last-synced timestamp &amp; drift check for every layer</span>
      </div>
      <div class="sync-grid" id="coreSyncGrid"></div>
      <div class="agents-grid" id="agentsSyncGrid"></div>
    </section>

    <!-- 2. SHORT-TERM RETENTION RADAR & LOG TIMELINE -->
    <section class="two-col">
      <div>
        <div class="sec-head">
          <h2>Short-Term Retention &amp; Promotion Radar</h2>
          <span id="shortRadarSub"></span>
        </div>
        <div class="table-wrap" id="shortRadarWrap"></div>
      </div>
      <div>
        <div class="sec-head">
          <h2>Recent Vault Activity (<code>log.md</code>)</h2>
          <span id="logCountSub"></span>
        </div>
        <div class="table-wrap log-list" id="logListWrap"></div>
      </div>
    </section>

    <!-- 2b. FRUSTRATIONS & GUARDRAILS -->
    <section>
      <div class="sec-head">
        <h2>Frustrations &amp; Guardrails</h2>
        <span id="frictionsSub"></span>
      </div>
      <div class="table-wrap" id="frictionsWrap"></div>
    </section>

    <!-- 3. PROJECTS & HANDOFFS -->
    <section>
      <div class="sec-head">
        <h2>Projects &amp; Agent Handoffs</h2>
        <span>Click any project to filter the Note Explorer below</span>
      </div>
      <div class="table-wrap" id="projectsTableWrap"></div>
    </section>

    <!-- 4. INTERACTIVE NOTE EXPLORER -->
    <section>
      <div class="sec-head">
        <h2>Note Explorer</h2>
        <span id="explorerCountLabel"></span>
      </div>
      <div class="filters">
        <input type="search" id="searchInput" class="search-in" placeholder="Filter by title, body preview, tag, or path..." />
        <select id="projectSelect" class="select-in">
          <option value="">All projects (+ global profile)</option>
        </select>
        <button class="pill-btn active" data-tier="">All Tiers</button>
        <button class="pill-btn" data-tier="profile">profile</button>
        <button class="pill-btn" data-tier="tech">tech</button>
        <button class="pill-btn" data-tier="long">long</button>
        <button class="pill-btn" data-tier="short">short</button>
        <button class="pill-btn" data-tier="archive">archive</button>
      </div>
      <div class="table-wrap" id="notesTableWrap"></div>
    </section>
  </main>

  <script id="telemetry-data" type="application/json">__TELEMETRY_JSON__</script>
  <script>
    const API_TOKEN = __API_TOKEN_JSON__;
    let DATA = JSON.parse(document.getElementById('telemetry-data').textContent);
    let activeTier = '';
    let activeProject = '';
    let searchQuery = '';

    function esc(s) {
      if (s === null || s === undefined) return '';
      return String(s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function fmtTime(iso) {
      if (!iso) return '<span class="muted">never</span>';
      const d = new Date(iso);
      if (isNaN(d.getTime())) return esc(iso);
      const diffSec = Math.round((Date.now() - d.getTime()) / 1000);
      let rel;
      if (diffSec < 5) rel = 'just now';
      else if (diffSec < 60) rel = diffSec + 's ago';
      else if (diffSec < 3600) rel = Math.floor(diffSec / 60) + 'm ago';
      else if (diffSec < 86400) rel = Math.floor(diffSec / 3600) + 'h ago';
      else rel = Math.floor(diffSec / 86400) + 'd ago';
      const exact = d.toLocaleString();
      return `<span title="${esc(exact)}">${esc(rel)} &bull; <span class="muted">${esc(exact)}</span></span>`;
    }

    function fmtBytes(b) {
      if (!b) return '0 B';
      if (b < 1024) return b + ' B';
      if (b < 1048576) return (b / 1024).toFixed(1) + ' KB';
      return (b / 1048576).toFixed(2) + ' MB';
    }

    function tierBadge(tier) {
      const map = { profile: 'b-cyan', tech: 'b-violet', long: 'b-info', short: 'b-warn', archive: 'b-muted' };
      return `<span class="badge ${map[tier] || 'b-info'}">${esc(tier)}</span>`;
    }

    function showToast(msg, warn = false) {
      const box = document.getElementById('toastBox');
      document.getElementById('toastMsg').textContent = msg;
      box.classList.toggle('warn', warn);
      box.classList.add('show');
    }

    function renderAll() {
      const s = DATA.summary;
      document.getElementById('vaultPathLabel').textContent = `${DATA.vault_dir} (v${DATA.version})`;
      document.getElementById('snapshotTimeLabel').innerHTML = `Snapshot: ${fmtTime(DATA.generated_at)}`;

      const total = Math.max(1, s.total_notes);
      const pPct = ((s.by_tier.profile || 0) / total * 100).toFixed(1);
      const tPct = ((s.by_tier.tech || 0) / total * 100).toFixed(1);
      const lPct = ((s.by_tier.long || 0) / total * 100).toFixed(1);
      const sPct = ((s.by_tier.short || 0) / total * 100).toFixed(1);
      const aPct = ((s.by_tier.archive || 0) / total * 100).toFixed(1);

      const kindsText = Object.entries(s.by_kind || {})
        .sort((a, b) => b[1] - a[1])
        .map(([k, v]) => `${k}: ${v}`)
        .join(' · ') || 'no notes yet';

      document.getElementById('kpiGrid').innerHTML = `
        <div class="card">
          <div class="kpi-label">Total Synced Notes</div>
          <div class="kpi-val">${s.total_notes}</div>
          <div class="tier-bar">
            <div style="width:${pPct}%;background:var(--cyan)" title="profile: ${s.by_tier.profile || 0}"></div>
            <div style="width:${tPct}%;background:var(--violet)" title="tech: ${s.by_tier.tech || 0}"></div>
            <div style="width:${lPct}%;background:var(--blue)" title="long: ${s.by_tier.long || 0}"></div>
            <div style="width:${sPct}%;background:var(--amber)" title="short: ${s.by_tier.short || 0}"></div>
            <div style="width:${aPct}%;background:var(--text-2)" title="archive: ${s.by_tier.archive || 0}"></div>
          </div>
          <div class="kpi-sub">profile ${s.by_tier.profile || 0} &bull; tech ${s.by_tier.tech || 0} &bull; long ${s.by_tier.long || 0} &bull; short ${s.by_tier.short || 0} &bull; archive ${s.by_tier.archive || 0}</div>
        </div>
        <div class="card">
          <div class="kpi-label">By Note Kind</div>
          <div class="kpi-val">${Object.keys(s.by_kind || {}).length} <span style="font-size:0.95rem;color:var(--text-2);font-weight:500;">kinds</span></div>
          <div class="kpi-sub">${esc(kindsText)}</div>
        </div>
        <div class="card">
          <div class="kpi-label">Recall Reinforcements</div>
          <div class="kpi-val" style="color:var(--cyan)">${s.total_hits} <span style="font-size:0.95rem;color:var(--text-2);font-weight:500;">hits</span></div>
          <div class="kpi-sub">${s.promotion_candidates_count} short note(s) ready for promotion (&ge;${DATA.promote_threshold} hits)</div>
        </div>
        <div class="card">
          <div class="kpi-label">Projects &amp; Handoffs</div>
          <div class="kpi-val">${s.project_count} <span style="font-size:0.95rem;color:var(--text-2);font-weight:500;">projects</span></div>
          <div class="kpi-sub">${s.open_handoffs_count} open handoff(s) &bull; ${s.expiring_soon_count} expiring &le;3d</div>
        </div>
      `;

      // Core Sync Matrix (SQLite FTS5 + Git)
      const idx = DATA.sync_matrix.index;
      const git = DATA.sync_matrix.git;
      const idxBadge = !idx.exists
        ? '<span class="badge b-err">Missing</span>'
        : idx.has_drift
          ? '<span class="badge b-warn">Drift Detected</span>'
          : '<span class="badge b-ok">In Sync</span>';

      const gitBadge = !git.is_repo
        ? '<span class="badge b-muted">No Git</span>'
        : git.dirty_files_count > 0
          ? `<span class="badge b-warn">${git.dirty_files_count} uncommitted</span>`
          : '<span class="badge b-ok">Clean</span>';

      document.getElementById('coreSyncGrid').innerHTML = `
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <strong>SQLite FTS5 Search Index</strong>
            ${idxBadge}
          </div>
          <div class="row-kv"><span class="row-k">Last indexed / synced</span><span class="row-v">${fmtTime(idx.last_synced_at)}</span></div>
          <div class="row-kv"><span class="row-k">Latest Markdown edit</span><span class="row-v">${fmtTime(idx.latest_note_modified_at)}</span></div>
          <div class="row-kv"><span class="row-k">Indexed vs Disk notes</span><span class="row-v">${idx.indexed_count} / ${idx.disk_note_count}</span></div>
          <div class="row-kv"><span class="row-k">Engine &amp; Size</span><span class="row-v">FTS5 ${idx.wal_mode ? '+ WAL' : ''} &bull; ${fmtBytes(idx.size_bytes)}</span></div>
        </div>
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <strong>Vault Git History &amp; Remote Sync</strong>
            ${gitBadge}
          </div>
          <div class="row-kv"><span class="row-k">Last local commit</span><span class="row-v">${fmtTime(git.last_commit_at)}</span></div>
          <div class="row-kv"><span class="row-k">Commit message</span><span class="row-v">${git.last_commit_subject ? esc(git.last_commit_subject.slice(0, 46)) : '<span class="muted">—</span>'}</span></div>
          <div class="row-kv"><span class="row-k">Remote sync (${esc(git.branch || 'local')})</span><span class="row-v">${git.has_remote ? fmtTime(git.last_remote_sync_at) : '<span class="muted">Local-only (no remote)</span>'}</span></div>
          <div class="row-kv"><span class="row-k">Remote status</span><span class="row-v">${git.has_remote ? `ahead ${git.ahead_count} / behind ${git.behind_count}` : '<span class="muted">Add private remote for multi-PC sync</span>'}</span></div>
        </div>
      `;

      // Per-Agent Sync Cards
      document.getElementById('agentsSyncGrid').innerHTML = (DATA.sync_matrix.agents || []).map(a => {
        const allOk = a.mcp.configured && a.hooks.configured && (!a.rules.supported || (a.rules.configured && !a.rules.has_drift));
        const topBadge = !a.installed
          ? '<span class="badge b-muted">Not Installed</span>'
          : allOk
            ? '<span class="badge b-ok">Synced</span>'
            : '<span class="badge b-warn">Needs Sync</span>';

        const rulesVal = !a.rules.supported
          ? '<span class="badge b-info">Via MCP + SessionStart Hook</span>'
          : !a.rules.configured
            ? '<span class="badge b-err">Not Applied</span>'
            : a.rules.has_drift
              ? `<span class="badge b-warn">Profile Drift</span> ${fmtTime(a.rules.last_synced_at)}`
              : fmtTime(a.rules.last_synced_at);

        return `
          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
              <strong style="text-transform:capitalize">${esc(a.agent)}</strong>
              ${topBadge}
            </div>
            <div class="row-kv">
              <span class="row-k">MCP Server ${a.mcp.configured ? '<span class="badge b-ok">OK</span>' : '<span class="badge b-err">Off</span>'}</span>
              <span class="row-v">${fmtTime(a.mcp.last_synced_at)}</span>
            </div>
            <div class="row-kv">
              <span class="row-k">Hooks ${a.hooks.configured ? '<span class="badge b-ok">OK</span>' : '<span class="badge b-err">Off</span>'}</span>
              <span class="row-v">${fmtTime(a.hooks.last_synced_at)}</span>
            </div>
            <div class="row-kv">
              <span class="row-k">Global Rules</span>
              <span class="row-v">${rulesVal}</span>
            </div>
          </div>
        `;
      }).join('');

      // Short-Term Retention Radar
      const shortNotes = (DATA.notes || [])
        .filter(n => n.tier === 'short')
        .sort((a, b) => (b.hits - a.hits) || ((a.days_until_expiry ?? 999) - (b.days_until_expiry ?? 999)));
      document.getElementById('shortRadarSub').textContent = `${shortNotes.length} active short-term note(s) • threshold: ${DATA.promote_threshold} hits`;

      if (!shortNotes.length) {
        document.getElementById('shortRadarWrap').innerHTML = '<div style="padding:18px;color:var(--text-2);font-size:0.86rem;">No short-term notes currently active.</div>';
      } else {
        document.getElementById('shortRadarWrap').innerHTML = `
          <table>
            <thead>
              <tr>
                <th>Note</th>
                <th>Project</th>
                <th>Promotion (${DATA.promote_threshold} hits)</th>
                <th>TTL / Expires</th>
                <th>Last Modified</th>
              </tr>
            </thead>
            <tbody>
              ${shortNotes.slice(0, 12).map(n => {
                const pct = Math.min(100, Math.round((n.hits / DATA.promote_threshold) * 100));
                const fillCol = n.promotion_ready ? 'var(--emerald)' : 'var(--cyan)';
                let ttlBadge = '<span class="badge b-info">Pinned</span>';
                if (!n.pinned && n.expires_at) {
                  const d = n.days_until_expiry;
                  const cls = d !== null && d < 0 ? 'b-err' : (d !== null && d <= 3 ? 'b-warn' : 'b-muted');
                  const lbl = d === null ? n.expires_at : (d < 0 ? `expired (${Math.abs(d)}d)` : `${d}d left (${n.expires_at})`);
                  ttlBadge = `<span class="badge ${cls}">${esc(lbl)}</span>`;
                }
                return `
                  <tr>
                    <td><strong>${esc(n.title)}</strong><div class="muted mono" style="font-size:0.72rem">${esc(n.kind)}</div></td>
                    <td class="mono">${esc(n.project || '—')}</td>
                    <td class="mono">
                      <span class="prog-track"><span class="prog-fill" style="width:${pct}%;background:${fillCol}"></span></span>
                      ${n.hits}/${DATA.promote_threshold} ${n.promotion_ready ? '<span class="badge b-ok">Ready</span>' : ''}
                    </td>
                    <td>${ttlBadge}</td>
                    <td class="mono" style="font-size:0.76rem">${fmtTime(n.modified_at)}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        `;
      }

      // Activity Log
      const logs = DATA.recent_logs || [];
      document.getElementById('logCountSub').textContent = `Latest ${logs.length} event(s)`;
      document.getElementById('logListWrap').innerHTML = logs.length
        ? logs.map(l => `
            <div class="log-item">
              <div style="display:flex;justify-content:space-between;gap:8px;">
                <span class="badge b-violet">${esc(l.action)}</span>
                <span class="mono muted" style="font-size:0.74rem">${esc(l.date)}</span>
              </div>
              <div style="margin-top:5px;color:var(--text-1)">${esc(l.detail || l.action)}</div>
            </div>
          `).join('')
        : '<div style="padding:18px;color:var(--text-2);font-size:0.86rem;">No log entries yet.</div>';

      // Projects Table
      const projs = DATA.projects || [];
      document.getElementById('projectsTableWrap').innerHTML = projs.length
        ? `
          <table>
            <thead>
              <tr>
                <th>Project</th>
                <th>Total Notes</th>
                <th>Long / Short / Archive</th>
                <th>Hits</th>
                <th>Handoff</th>
                <th>Last Activity</th>
              </tr>
            </thead>
            <tbody>
              ${projs.map(p => {
                let hBadge = '<span class="muted">—</span>';
                if (p.handoff && p.handoff.exists) {
                  const cls = p.handoff.status === 'open' ? 'b-warn' : 'b-ok';
                  hBadge = `<span class="badge ${cls}" title="${esc(p.handoff.summary)}">${esc(p.handoff.status)} (${esc(p.handoff.from_agent || 'agent')})</span>`;
                }
                return `
                  <tr class="clickable" onclick="filterByProject('${esc(p.name)}')">
                    <td class="mono"><strong>${esc(p.name)}</strong></td>
                    <td class="mono">${p.note_count}</td>
                    <td class="mono">
                      <span style="color:var(--emerald)">${p.tiers.long || 0}</span> /
                      <span style="color:var(--amber)">${p.tiers.short || 0}</span> /
                      <span class="muted">${p.tiers.archive || 0}</span>
                    </td>
                    <td class="mono">${p.total_hits}</td>
                    <td>${hBadge}</td>
                    <td class="mono" style="font-size:0.76rem">${fmtTime(p.last_activity_at)}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        `
        : '<div style="padding:18px;color:var(--text-2);">No projects found in vault yet.</div>';

      // Populate Frustrations & Guardrails
      const fr = DATA.frictions || { total: 0, recurrent_count: 0, promoted_count: 0, by_category: {}, items: [] };
      const catSummary = Object.entries(fr.by_category || {})
        .sort((a, b) => b[1] - a[1])
        .map(([k, v]) => `${k}: ${v}`)
        .join(' · ');
      document.getElementById('frictionsSub').textContent = fr.total
        ? `${fr.total} guardrail(s) • ${fr.recurrent_count} recurrent • ${catSummary}`
        : 'No frustrations recorded yet';
      document.getElementById('frictionsWrap').innerHTML = fr.items && fr.items.length
        ? `
          <table>
            <thead>
              <tr>
                <th>Category</th>
                <th>Prevention Rule</th>
                <th>Scope</th>
                <th>Recurrence</th>
                <th>Last Seen</th>
              </tr>
            </thead>
            <tbody>
              ${fr.items.slice(0, 40).map(f => {
                const scopeLabel = f.tier === 'tech'
                  ? 'tech/' + ((f.stack && f.stack[0]) || 'general')
                  : (f.tier === 'profile' ? 'global' : (f.project || '_general'));
                const recBadge = f.recurrence >= 2
                  ? `<span class="badge b-warn">x${f.recurrence}</span>`
                  : `<span class="badge b-muted">x1</span>`;
                return `
                  <tr>
                    <td><span class="badge b-violet">${esc(f.category)}</span></td>
                    <td><strong>${esc(f.prevention)}</strong></td>
                    <td class="mono" style="font-size:0.78rem">${esc(scopeLabel)}</td>
                    <td>${recBadge}</td>
                    <td class="mono" style="font-size:0.76rem">${esc(f.last_accessed || '—')}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        `
        : '<div style="padding:18px;color:var(--text-2);font-size:0.86rem;">No frustrations recorded yet. Agents will populate guardrails automatically via <code>memory_record_friction</code>.</div>';

      // Populate Project Select preserving activeProject
      const sel = document.getElementById('projectSelect');
      sel.innerHTML = '<option value="">All projects (+ global profile)</option>' +
        projs.map(p => `<option value="${esc(p.name)}" ${p.name === activeProject ? 'selected' : ''}>${esc(p.name)} (${p.note_count})</option>`).join('');

      renderNotesTable();
    }

    function renderNotesTable() {
      const q = searchQuery.trim().toLowerCase();
      const filtered = (DATA.notes || []).filter(n => {
        if (activeTier && n.tier !== activeTier) return false;
        if (activeProject && n.project !== activeProject) return false;
        if (!q) return true;
        const hay = `${n.title} ${n.path} ${n.kind} ${(n.tags || []).join(' ')} ${n.preview}`.toLowerCase();
        return hay.includes(q);
      });

      document.getElementById('explorerCountLabel').textContent = `Showing ${filtered.length} of ${(DATA.notes || []).length} notes (click a row to inspect)`;

      if (!filtered.length) {
        document.getElementById('notesTableWrap').innerHTML = '<div style="padding:18px;color:var(--text-2);">No notes match the current filter.</div>';
        return;
      }

      document.getElementById('notesTableWrap').innerHTML = `
        <table>
          <thead>
            <tr>
              <th>Title</th>
              <th>Tier</th>
              <th>Kind</th>
              <th>Project</th>
              <th>Hits</th>
              <th>Last Accessed</th>
              <th>Last Modified</th>
            </tr>
          </thead>
          <tbody>
            ${filtered.slice(0, 120).map((n, idx) => `
              <tr class="clickable" onclick="toggleDetail(${idx})">
                <td><strong>${esc(n.title)}</strong></td>
                <td>${tierBadge(n.tier)}</td>
                <td class="mono" style="font-size:0.78rem">${esc(n.kind)}</td>
                <td class="mono" style="font-size:0.78rem">${esc(n.project || '_profile')}</td>
                <td class="mono">${n.hits}</td>
                <td class="mono" style="font-size:0.76rem">${esc(n.last_accessed || '—')}</td>
                <td class="mono" style="font-size:0.76rem">${fmtTime(n.modified_at)}</td>
              </tr>
              <tr>
                <td colspan="7" style="padding:0;border-bottom:none;">
                  <div class="note-detail" id="nd-${idx}">
                    <div class="mono muted" style="font-size:0.75rem;margin-bottom:6px;">
                      path: ${esc(n.path)} &bull; created: ${esc(n.created_at)} ${n.expires_at ? '&bull; expires: ' + esc(n.expires_at) : ''} ${n.pinned ? '&bull; pinned' : ''}
                    </div>
                    <div style="margin-bottom:6px;">
                      ${(n.tags || []).map(t => `<span class="badge b-violet" style="margin-right:4px">#${esc(t)}</span>`).join('')}
                    </div>
                    <div>${esc(n.preview || '(empty note body)')}</div>
                  </div>
                </td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      `;
    }

    window.toggleDetail = function(idx) {
      const el = document.getElementById('nd-' + idx);
      if (el) el.classList.toggle('open');
    };

    window.filterByProject = function(proj) {
      activeProject = activeProject === proj ? '' : proj;
      document.getElementById('projectSelect').value = activeProject;
      renderNotesTable();
      document.getElementById('notesTableWrap').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    };

    document.getElementById('searchInput').addEventListener('input', e => {
      searchQuery = e.target.value;
      renderNotesTable();
    });

    document.getElementById('projectSelect').addEventListener('change', e => {
      activeProject = e.target.value;
      renderNotesTable();
    });

    document.querySelectorAll('.filters .pill-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.filters .pill-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        activeTier = btn.dataset.tier || '';
        renderNotesTable();
      });
    });

    document.getElementById('syncNowBtn').addEventListener('click', async () => {
      const btn = document.getElementById('syncNowBtn');
      const txt = document.getElementById('syncBtnText');

      if (!API_TOKEN || window.location.protocol === 'file:') {
        try { await navigator.clipboard.writeText('my-memory dashboard'); } catch (_) {}
        showToast('Static snapshot mode: copied `my-memory dashboard` to clipboard. Run it in terminal for live 1-click sync.', true);
        return;
      }

      btn.disabled = true;
      btn.classList.add('loading');
      txt.textContent = 'Syncing...';
      try {
        const resp = await fetch('/api/sync', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-My-Memory-Token': API_TOKEN,
          },
          body: '{}',
        });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const payload = await resp.json();
        DATA = payload.telemetry;
        renderAll();
        const c = payload.consolidate || {};
        const pCount = (c.promoted_to_long || []).length + (c.promoted_to_profile || []).length;
        const aCount = (c.archived || []).length;
        const remMsg = payload.remote_synced ? ' + pushed to Git remote' : (payload.remote_error ? ' (remote skipped: offline)' : '');
        showToast(`Sync complete: ${DATA.summary.total_notes} notes indexed, ${pCount} promoted, ${aCount} archived${remMsg}.`);
      } catch (err) {
        try { await navigator.clipboard.writeText('my-memory dashboard'); } catch (_) {}
        showToast('Local dashboard server is no longer running. Copied `my-memory dashboard` to clipboard.', true);
      } finally {
        btn.disabled = false;
        btn.classList.remove('loading');
        txt.textContent = 'Sync Now';
      }
    });

    renderAll();
    setInterval(renderAll, 30000);
  </script>
</body>
</html>
"""


def render_dashboard_html(telemetry: dict[str, Any], *, api_token: str | None = None) -> str:
    """Render standalone HTML telemetry dashboard with embedded JSON data."""
    safe_json = json.dumps(telemetry, ensure_ascii=False).replace("</", "<\\/")
    token_json = json.dumps(api_token)
    return (
        _DASHBOARD_HTML_TEMPLATE
        .replace("__TELEMETRY_JSON__", safe_json)
        .replace("__API_TOKEN_JSON__", token_json)
    )


def write_dashboard_html(
    vault_dir: Path,
    *,
    output_path: Path | None = None,
    home_dir: Path | None = None,
) -> Path:
    """Collect telemetry and write a static standalone HTML dashboard file."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        init_vault(vault_resolved)
    target = (output_path or (vault_resolved / ".index" / "dashboard.html")).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    telemetry = collect_telemetry(vault_resolved, home_dir=home_dir)
    target.write_text(render_dashboard_html(telemetry, api_token=None), encoding="utf-8")
    return target


def create_dashboard_server(
    vault_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    home_dir: Path | None = None,
) -> tuple[ThreadingHTTPServer, str, str]:
    """Create a 127.0.0.1 ThreadingHTTPServer serving the live dashboard and POST /api/sync."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        init_vault(vault_resolved)
    token = secrets.token_urlsafe(24)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return  # Keep terminal output quiet and clean

        def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                telemetry = collect_telemetry(vault_resolved, home_dir=home_dir)
                html_bytes = render_dashboard_html(telemetry, api_token=token).encode("utf-8")
                self._send_bytes(200, "text/html; charset=utf-8", html_bytes)
                return
            if path == "/api/telemetry":
                telemetry = collect_telemetry(vault_resolved, home_dir=home_dir)
                raw = json.dumps(telemetry, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, "application/json; charset=utf-8", raw)
                return
            self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path != "/api/sync":
                self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")
                return

            req_tok = self.headers.get("X-My-Memory-Token", "")
            if not secrets.compare_digest(req_tok, token):
                self._send_bytes(403, "application/json; charset=utf-8", b'{"ok":false,"error":"Forbidden"}')
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                _ = self.rfile.read(length)

            result = perform_dashboard_sync(vault_resolved, home_dir=home_dir)
            raw = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self._send_bytes(200, "application/json; charset=utf-8", raw)

    server = ThreadingHTTPServer((host, port), _Handler)
    actual_port = server.server_address[1]
    base_url = f"http://{host}:{actual_port}"
    return server, base_url, token


def open_in_browser(url_or_path: str) -> bool:
    """Open URL or HTML file in Google Chrome on Windows if present, otherwise default browser."""
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
        for chrome in candidates:
            if chrome.is_file():
                try:
                    subprocess.Popen([str(chrome), "--new-tab", url_or_path])
                    return True
                except OSError:
                    pass
    try:
        return webbrowser.open(url_or_path)
    except Exception:
        return False
