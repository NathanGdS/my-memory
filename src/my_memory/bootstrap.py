"""Cold-start bootstrapper: discover installed agents, import curated rules/memories & recent sessions, and consolidate."""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import yaml

from my_memory.consolidate import append_log_entries, consolidate_vault
from my_memory.models import Note, add_days_iso, parse_markdown_note, slugify
from my_memory.profile_sync import END_MARKER, START_MARKER
from my_memory.sanitize import clean_prompt_text, sanitize_secrets
from my_memory.vault import init_vault, list_note_files

DEFAULT_BOOTSTRAP_DAYS = 14
DEFAULT_BOOTSTRAP_TTL_DAYS = 14
MAX_SESSIONS_PER_PROJECT = 6
MAX_PROMPTS_PER_SESSION = 3

_MANAGED_BLOCK_RE = re.compile(
    rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}",
    re.DOTALL,
)
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_UUID_HEX_RE = re.compile(r"^[0-9a-f]{6,}$", re.IGNORECASE)

_NOISE_PATH_SUBSTRINGS = (
    "scratch-workspaces",
    "appdata-local-claude-data",
    "appdata/local/claude/data",
    "appdata\\local\\claude\\data",
    "appdata-local-temp",
    "appdata/local/temp",
    "appdata\\local\\temp",
    "/.gemini/",
    "\\.gemini\\",
    "/.agents/skills",
    "\\.agents\\skills",
    "/.claude/skills",
    "\\.claude\\skills",
    "pytest-of-",
    "/tmp/",
    "\\temp\\",
)


@dataclass
class ImportedItem:
    source_agent: str
    tier: str
    project: str | None
    title: str
    path: str


@dataclass
class SessionDigest:
    agent: str
    project: str
    updated_at: dt.datetime
    title: str
    branch: str = ""
    prompts: list[str] = field(default_factory=list)
    files_touched: list[str] = field(default_factory=list)


@dataclass
class BootstrapResult:
    dry_run: bool
    detected_agents: list[str] = field(default_factory=list)
    imported_profile: list[ImportedItem] = field(default_factory=list)
    imported_long: list[ImportedItem] = field(default_factory=list)
    imported_short: list[ImportedItem] = field(default_factory=list)
    skipped_existing: int = 0
    indexed_notes: int = 0
    committed: bool = False


def _split_any_path(raw_path: str) -> list[str]:
    return [p for p in re.split(r"[/\\]+", raw_path.strip()) if p and not p.endswith(":")]


def _is_noise_path(raw: str) -> bool:
    low = raw.lower()
    if any(sub in low for sub in _NOISE_PATH_SUBSTRINGS):
        return True
    parts = _split_any_path(raw)
    if parts and parts[-1].lower() in (".claude", ".codex", ".antigravity", "claude", "temp", "tmp"):
        return True
    return False


def _project_slug_from_cwd(cwd: str, *, home: Path) -> str | None:
    if not cwd or _is_noise_path(cwd):
        return None
    try:
        resolved = Path(cwd)
        if resolved == home:
            return None
    except Exception:
        pass
    parts = _split_any_path(cwd)
    if not parts:
        return None

    # Resolve git worktree paths back to their parent repository:
    # e.g. D:\Projetos\nahshot\.claude\worktrees\pr-audit-19-52ce2e -> nahshot
    # or   /code/my-app/.worktrees/feat-auth -> my-app
    lower_parts = [p.lower() for p in parts]
    for i, lp in enumerate(lower_parts):
        if lp in (".claude", ".codex") and i + 1 < len(lower_parts) and lower_parts[i + 1] == "worktrees" and i >= 1:
            parts = parts[:i]
            break
        if lp in (".worktrees", "worktrees") and i >= 1:
            parts = parts[:i]
            break

    leaf = parts[-1]
    if leaf.startswith(".") or _UUID_HEX_RE.match(leaf):
        return None
    slug = slugify(leaf, max_len=48)
    return None if slug == "note" else slug


def _project_slug_from_claude_dirname(dirname: str) -> str | None:
    """Best-effort project name extraction from Claude's encoded folder name when no jsonl cwd exists."""
    low = dirname.lower()
    if any(
        sub in low
        for sub in ("scratch-workspaces", "--claude", "appdata-local-temp", "appdata-roaming", "appdata-local-claude")
    ):
        return None
    # Strip --claude-worktrees-<leaf> suffix in encoded directory names
    wt_idx = low.find("--claude-worktrees-")
    if wt_idx > 0:
        dirname = dirname[:wt_idx]
    # Split by '--' or '-' segments and pick meaningful tail if not UUID noise
    chunks = [c for c in dirname.split("-") if c and len(c) > 1]
    while chunks and (_UUID_HEX_RE.match(chunks[-1]) or chunks[-1].lower() in ("default",)):
        chunks.pop()
    if not chunks:
        return None
    # Common workspace roots like Projetos / code / repos / src / work
    markers = {"projetos", "projects", "code", "repos", "github", "work", "workspace", "ia"}
    last_marker_idx = -1
    for i, tok in enumerate(chunks):
        if tok.lower() in markers and i + 1 < len(chunks):
            last_marker_idx = i
    if last_marker_idx != -1:
        candidate = "-".join(chunks[last_marker_idx + 1 :])
    else:
        candidate = "-".join(chunks[-2:]) if len(chunks) >= 2 else chunks[-1]
    if len(candidate) > 48 or _UUID_HEX_RE.match(candidate.replace("-", "")):
        return None
    slug = slugify(candidate, max_len=48)
    return None if slug in ("note", "users", "home") else slug


def _existing_note_ids(vault_dir: Path) -> set[str]:
    ids: set[str] = set()
    vault_resolved = vault_dir.resolve()
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        ids.add(note.id)
        ids.add(fpath.stem)
    return ids


def _strip_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    m = _FRONTMATTER_RE.match(raw)
    if not m:
        return {}, raw.strip()
    loaded = yaml.safe_load(m.group(1))
    meta = loaded if isinstance(loaded, dict) else {}
    return meta, raw[m.end() :].strip()


def _extract_claude_user_text(message_obj: Any) -> str:
    if not isinstance(message_obj, dict):
        return ""
    content = message_obj.get("content")
    if isinstance(content, str):
        return clean_prompt_text(content)
    if isinstance(content, list):
        texts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                t = clean_prompt_text(str(item.get("text") or ""))
                if t:
                    texts.append(t)
        return " ".join(texts).strip()[:240]
    return ""


def _extract_claude_touched_files(obj: dict[str, Any], cwd: str) -> list[str]:
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return []
    content = msg.get("content")
    if not isinstance(content, list):
        return []
    touched: list[str] = []
    cwd_norm = cwd.replace("\\", "/").rstrip("/") + "/" if cwd else ""
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        inp = block.get("input")
        if not isinstance(inp, dict):
            continue
        raw_fp = inp.get("file_path") or inp.get("path")
        if isinstance(raw_fp, str) and raw_fp.strip():
            fp_norm = raw_fp.replace("\\", "/")
            if cwd_norm and fp_norm.lower().startswith(cwd_norm.lower()):
                fp_norm = fp_norm[len(cwd_norm) :]
            touched.append(fp_norm)
    return touched


def _parse_claude_jsonl_session(
    jsonl_path: Path,
    *,
    cutoff: dt.datetime,
    home: Path,
) -> SessionDigest | None:
    try:
        mtime = dt.datetime.fromtimestamp(jsonl_path.stat().st_mtime, tz=dt.timezone.utc)
    except OSError:
        return None
    if mtime < cutoff:
        return None

    cwd = ""
    branch = ""
    custom_title = ""
    last_prompt = ""
    prompts: list[str] = []
    files_touched: list[str] = []

    try:
        with jsonl_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx > 600:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue

                if not cwd and isinstance(obj.get("cwd"), str):
                    cwd = obj["cwd"]
                if not branch and isinstance(obj.get("gitBranch"), str):
                    branch = obj["gitBranch"]

                ev_type = obj.get("type")
                if ev_type == "custom-title" and isinstance(obj.get("customTitle"), str):
                    custom_title = clean_prompt_text(obj["customTitle"], max_chars=120)
                elif ev_type == "last-prompt" and isinstance(obj.get("lastPrompt"), str):
                    last_prompt = clean_prompt_text(obj["lastPrompt"], max_chars=180)
                elif ev_type == "user":
                    if obj.get("isSidechain"):
                        continue
                    txt = _extract_claude_user_text(obj.get("message"))
                    if txt and txt not in prompts and len(prompts) < MAX_PROMPTS_PER_SESSION:
                        prompts.append(txt)
                elif ev_type == "assistant":
                    for fp in _extract_claude_touched_files(obj, cwd):
                        if fp not in files_touched and len(files_touched) < 8:
                            files_touched.append(fp)
    except OSError:
        return None

    proj = _project_slug_from_cwd(cwd, home=home)
    if not proj:
        return None

    if last_prompt and last_prompt not in prompts:
        prompts.append(last_prompt)

    if not prompts and not custom_title and not files_touched:
        return None

    title = custom_title or (prompts[0][:90] if prompts else f"Claude session ({jsonl_path.stem[:8]})")
    return SessionDigest(
        agent="claude",
        project=proj,
        updated_at=mtime,
        title=title,
        branch=branch,
        prompts=prompts[:MAX_PROMPTS_PER_SESSION],
        files_touched=files_touched[:8],
    )


def _discover_codex_sessions(
    codex_dir: Path,
    *,
    cutoff: dt.datetime,
    home: Path,
) -> tuple[list[SessionDigest], list[tuple[str, str, str]]]:
    """Extract recent Codex sessions and any stage1 curated memories."""
    sessions: list[SessionDigest] = []
    curated: list[tuple[str, str, str]] = []  # (note_id, title, body)

    # 1. Check state_*.sqlite (pick highest version)
    state_dbs = sorted(codex_dir.glob("state_*.sqlite"))
    if state_dbs:
        latest_db = state_dbs[-1]
        try:
            conn = sqlite3.connect(f"file:{latest_db}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                cutoff_ts = int(cutoff.timestamp())
                rows = conn.execute(
                    """
                    SELECT id, cwd, title, name, first_user_message, preview, git_branch, updated_at
                    FROM threads
                    WHERE updated_at >= ? AND COALESCE(archived, 0) = 0
                    ORDER BY updated_at DESC
                    LIMIT 40
                    """,
                    (cutoff_ts,),
                ).fetchall()
                for r in rows:
                    cwd = str(r["cwd"] or "")
                    proj = _project_slug_from_cwd(cwd, home=home)
                    if not proj:
                        continue
                    ts = int(r["updated_at"] or cutoff_ts)
                    updated_dt = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
                    raw_title = str(r["name"] or r["title"] or "").strip()
                    first_msg = clean_prompt_text(str(r["first_user_message"] or ""))
                    preview = clean_prompt_text(str(r["preview"] or ""))
                    prompts = [p for p in dict.fromkeys([first_msg, preview]) if p]
                    title = clean_prompt_text(raw_title, max_chars=100) or (
                        prompts[0][:90] if prompts else f"Codex thread {str(r['id'])[:8]}"
                    )
                    if not prompts and not raw_title:
                        continue
                    sessions.append(
                        SessionDigest(
                            agent="codex",
                            project=proj,
                            updated_at=updated_dt,
                            title=title,
                            branch=str(r["git_branch"] or ""),
                            prompts=prompts[:MAX_PROMPTS_PER_SESSION],
                        )
                    )
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    # 1b. Fallback to ~/.codex/sessions/**/*.jsonl when state_*.sqlite had no threads
    sess_root = codex_dir / "sessions"
    if not sessions and sess_root.is_dir():
        jsonl_files = sorted(sess_root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for sf in jsonl_files[:25]:
            try:
                mtime = dt.datetime.fromtimestamp(sf.stat().st_mtime, tz=dt.timezone.utc)
            except OSError:
                continue
            if mtime < cutoff:
                continue
            cwd = ""
            prompts: list[str] = []
            try:
                with sf.open("r", encoding="utf-8", errors="replace") as fh:
                    for idx, line in enumerate(fh):
                        if idx > 300:
                            break
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
                        if not cwd and isinstance(payload.get("cwd"), str):
                            cwd = payload["cwd"]
                        role = payload.get("role") or obj.get("role")
                        if role == "user":
                            raw_txt = payload.get("message") or payload.get("text") or payload.get("content") or ""
                            if isinstance(raw_txt, list):
                                raw_txt = " ".join(
                                    str(b.get("text") or "") for b in raw_txt if isinstance(b, dict)
                                )
                            txt = clean_prompt_text(str(raw_txt))
                            if txt and txt not in prompts and len(prompts) < MAX_PROMPTS_PER_SESSION:
                                prompts.append(txt)
            except OSError:
                continue
            proj = _project_slug_from_cwd(cwd, home=home)
            if proj and prompts:
                sessions.append(
                    SessionDigest(
                        agent="codex",
                        project=proj,
                        updated_at=mtime,
                        title=prompts[0][:90],
                        prompts=prompts,
                    )
                )

    # 2. Check memories_*.sqlite (stage1_outputs)
    mem_dbs = sorted(codex_dir.glob("memories_*.sqlite"))
    if mem_dbs:
        latest_mem = mem_dbs[-1]
        try:
            conn = sqlite3.connect(f"file:{latest_mem}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT thread_id, rollout_slug, rollout_summary, raw_memory
                    FROM stage1_outputs
                    ORDER BY source_updated_at DESC
                    LIMIT 25
                    """
                ).fetchall()
                for r in rows:
                    body = sanitize_secrets(str(r["rollout_summary"] or r["raw_memory"] or "").strip())
                    if len(body) < 20:
                        continue
                    slug = slugify(str(r["rollout_slug"] or r["thread_id"] or "memory"), max_len=48)
                    note_id = f"codex-mem-{slug}"
                    title = str(r["rollout_slug"] or f"Codex Memory {str(r['thread_id'])[:8]}").replace("-", " ").title()
                    curated.append((note_id, title, body))
            finally:
                conn.close()
        except sqlite3.Error:
            pass

    return sessions, curated


def _uri_to_fs_path(uri: str) -> str:
    uri = uri.strip()
    if not uri:
        return ""
    if not uri.startswith("file://"):
        return uri
    parsed = urlparse(uri)
    raw_path = unquote(parsed.path or "")
    # Windows file:///D:/foo -> /D:/foo -> D:/foo
    if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
        raw_path = raw_path[1:]
    return raw_path


def _parse_iso_utc(raw_ts: Any) -> dt.datetime | None:
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        val = float(raw_ts)
        if val > 1e12:
            val /= 1000.0
        return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc)
    s = str(raw_ts).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _enrich_from_antigravity_transcript(
    transcript_path: Path,
    *,
    workspace_path: str,
) -> tuple[list[str], list[str], str]:
    """Extract (prompts, files_touched, inferred_workspace) from an Antigravity transcript.jsonl."""
    prompts: list[str] = []
    files_touched: list[str] = []
    ws_norm = workspace_path.replace("\\", "/").rstrip("/") + "/" if workspace_path else ""
    candidate_dirs: list[str] = []

    if not transcript_path.is_file():
        return prompts, files_touched, workspace_path

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx > 500:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue

                ev_type = str(obj.get("type") or "")
                if ev_type == "USER_INPUT":
                    txt = clean_prompt_text(str(obj.get("content") or ""))
                    if txt and txt not in prompts and len(prompts) < MAX_PROMPTS_PER_SESSION:
                        prompts.append(txt)
                elif isinstance(obj.get("tool_calls"), list):
                    for tc in obj["tool_calls"]:
                        if not isinstance(tc, dict):
                            continue
                        args = tc.get("args") or tc.get("arguments")
                        if not isinstance(args, dict):
                            continue
                        raw_fp = args.get("Path") or args.get("AbsolutePath") or args.get("TargetFile")
                        if not isinstance(raw_fp, str) or not raw_fp.strip():
                            continue
                        fp_norm = raw_fp.replace("\\", "/")
                        low_fp = fp_norm.lower()
                        if "/.gemini/antigravity/" in low_fp or "/.antigravity/" in low_fp:
                            continue
                        if ws_norm and low_fp.startswith(ws_norm.lower()):
                            rel_fp = fp_norm[len(ws_norm) :]
                            if rel_fp not in files_touched and len(files_touched) < 8:
                                files_touched.append(rel_fp)
                        else:
                            candidate_dirs.append(str(Path(fp_norm).parent))
                            if len(files_touched) < 8:
                                leaf_name = Path(fp_norm).name
                                if leaf_name and leaf_name not in files_touched:
                                    files_touched.append(leaf_name)
    except OSError:
        pass

    inferred_ws = workspace_path
    if not inferred_ws and candidate_dirs:
        inferred_ws = candidate_dirs[0]

    return prompts, files_touched, inferred_ws


def _discover_antigravity(
    ag_dirs: list[Path],
    *,
    cutoff: dt.datetime,
    home: Path,
) -> tuple[list[SessionDigest], list[tuple[str, str, str]]]:
    """Extract recent Antigravity sessions (from conversation_summaries.db + brain/) and Knowledge Items."""
    sessions: list[SessionDigest] = []
    curated: list[tuple[str, str, str]] = []  # (note_id, title, body)
    seen_conv_ids: set[str] = set()

    for ag_dir in ag_dirs:
        if not ag_dir.is_dir():
            continue

        brain_dir = ag_dir / "brain"

        # 1. Read conversation_summaries.db if present
        sum_db = ag_dir / "conversation_summaries.db"
        if sum_db.is_file():
            try:
                conn = sqlite3.connect(f"file:{sum_db}?mode=ro", uri=True, timeout=2.0)
                conn.row_factory = sqlite3.Row
                try:
                    rows = conn.execute(
                        """
                        SELECT conversation_id, title, preview, last_modified_time,
                               workspace_uris, parent_conversation_id, nesting_depth
                        FROM conversation_summaries
                        WHERE COALESCE(nesting_depth, 0) = 0
                          AND (parent_conversation_id IS NULL OR parent_conversation_id = '')
                        ORDER BY last_modified_time DESC
                        LIMIT 80
                        """
                    ).fetchall()
                    for r in rows:
                        cid = str(r["conversation_id"] or "").strip()
                        if not cid or cid in seen_conv_ids:
                            continue
                        mod_dt = _parse_iso_utc(r["last_modified_time"])
                        if mod_dt is None or mod_dt < cutoff:
                            continue

                        ws_path = ""
                        raw_uris = str(r["workspace_uris"] or "").strip()
                        if raw_uris:
                            try:
                                uris = json.loads(raw_uris)
                                if isinstance(uris, list) and uris:
                                    ws_path = _uri_to_fs_path(str(uris[0]))
                            except json.JSONDecodeError:
                                ws_path = _uri_to_fs_path(raw_uris)

                        t_path = brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"
                        t_prompts, files_touched, ws_path = _enrich_from_antigravity_transcript(
                            t_path, workspace_path=ws_path
                        )

                        proj = _project_slug_from_cwd(ws_path, home=home)
                        if not proj:
                            continue

                        raw_title = clean_prompt_text(str(r["title"] or ""), max_chars=110)
                        preview = clean_prompt_text(str(r["preview"] or ""), max_chars=220)
                        prompts = list(t_prompts)
                        if preview and preview not in prompts and len(prompts) < MAX_PROMPTS_PER_SESSION:
                            prompts.insert(0, preview)

                        if not raw_title and not prompts and not files_touched:
                            continue

                        title = raw_title or (prompts[0][:90] if prompts else f"Antigravity session {cid[:8]}")
                        seen_conv_ids.add(cid)
                        sessions.append(
                            SessionDigest(
                                agent="antigravity",
                                project=proj,
                                updated_at=mod_dt,
                                title=title,
                                prompts=prompts[:MAX_PROMPTS_PER_SESSION],
                                files_touched=files_touched[:8],
                            )
                        )
                finally:
                    conn.close()
            except sqlite3.Error:
                pass

        # 2. Fallback / supplement: scan recent brain/<cid>/.system_generated/logs/transcript.jsonl directly
        if brain_dir.is_dir():
            conv_dirs = sorted(
                [d for d in brain_dir.iterdir() if d.is_dir()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for cdir in conv_dirs[:30]:
                cid = cdir.name
                if cid in seen_conv_ids:
                    continue
                t_path = cdir / ".system_generated" / "logs" / "transcript.jsonl"
                target_stat = t_path if t_path.is_file() else cdir
                try:
                    mtime = dt.datetime.fromtimestamp(target_stat.stat().st_mtime, tz=dt.timezone.utc)
                except OSError:
                    continue
                if mtime < cutoff:
                    continue

                prompts, files_touched, ws_path = _enrich_from_antigravity_transcript(t_path, workspace_path="")
                proj = _project_slug_from_cwd(ws_path, home=home)
                if not proj or (not prompts and not files_touched):
                    continue

                title = prompts[0][:90] if prompts else f"Antigravity session {cid[:8]}"
                seen_conv_ids.add(cid)
                sessions.append(
                    SessionDigest(
                        agent="antigravity",
                        project=proj,
                        updated_at=mtime,
                        title=title,
                        prompts=prompts[:MAX_PROMPTS_PER_SESSION],
                        files_touched=files_touched[:8],
                    )
                )

        # 3. Curated Antigravity Knowledge Items (knowledge/<slug>/artifacts/*.md)
        kn_dir = ag_dir / "knowledge"
        if kn_dir.is_dir():
            for item_dir in sorted(kn_dir.iterdir()):
                if not item_dir.is_dir():
                    continue
                md_files = sorted(item_dir.rglob("*.md"))
                for mf in md_files[:5]:
                    raw_md = mf.read_text(encoding="utf-8", errors="replace")
                    _, body = _strip_frontmatter(raw_md)
                    body = sanitize_secrets(body)
                    if len(body) < 20:
                        continue
                    slug = slugify(f"{item_dir.name}-{mf.stem}", max_len=52)
                    nid = f"agy-ki-{slug}"
                    title = f"{item_dir.name.replace('-', ' ').title()} — {mf.stem.replace('_', ' ').title()}"
                    curated.append((nid, title, body))

    return sessions, curated


def _write_imported_note(
    vault_dir: Path,
    *,
    note_id: str,
    rel_posix: str,
    title: str,
    body: str,
    tier: str,
    kind: str,
    project: str | None,
    tags: list[str],
    today_str: str,
    ttl_days: int | None = None,
    pinned: bool = False,
) -> Note:
    expires_at = add_days_iso(today_str, ttl_days) if (tier == "short" and ttl_days and not pinned) else None
    note = Note(
        path=rel_posix,
        id=note_id,
        title=title,
        tier=tier,
        kind=kind,
        project=project,
        tags=tags,
        created_at=today_str,
        last_accessed=today_str,
        expires_at=expires_at,
        hits=0,
        pinned=pinned or (tier == "profile"),
        supersedes=None,
        body=body.strip(),
    )
    dest = vault_dir.resolve() / Path(rel_posix)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(note.to_markdown(), encoding="utf-8")
    return note


def bootstrap_vault(
    vault_dir: Path,
    *,
    home_dir: Path | None = None,
    days: int = DEFAULT_BOOTSTRAP_DAYS,
    ttl_days: int = DEFAULT_BOOTSTRAP_TTL_DAYS,
    dry_run: bool = False,
    overwrite: bool = False,
    auto_commit: bool = True,
    now: dt.datetime | None = None,
) -> BootstrapResult:
    """Scan installed agents, import global rules, curated memories, and recent sessions, then consolidate."""
    vault_resolved = vault_dir.resolve()
    home = (home_dir or Path.home()).expanduser().resolve()
    ref_now = now or dt.datetime.now(tz=dt.timezone.utc)
    today_str = ref_now.date().isoformat()
    cutoff = ref_now - dt.timedelta(days=max(1, days))

    if not dry_run and not vault_resolved.exists():
        init_vault(vault_resolved)

    existing_ids = set() if overwrite else (_existing_note_ids(vault_resolved) if vault_resolved.exists() else set())
    result = BootstrapResult(dry_run=dry_run)
    all_sessions: list[SessionDigest] = []

    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    antigravity_dirs = [
        home / ".gemini" / "antigravity",
        home / ".antigravity",
        home / ".config" / "antigravity",
    ]

    # --- 1. CLAUDE CODE ---
    if claude_dir.is_dir() or (home / ".claude.json").is_file():
        result.detected_agents.append("claude")

        # 1a. Global ~/.claude/CLAUDE.md -> profile/
        claude_md = claude_dir / "CLAUDE.md"
        if claude_md.is_file():
            raw_cmd = claude_md.read_text(encoding="utf-8", errors="replace")
            stripped = _MANAGED_BLOCK_RE.sub("", raw_cmd).strip()
            stripped = sanitize_secrets(stripped)
            if len(stripped) >= 20:
                nid = "imported-claude-global-rules"
                rel = f"profile/{nid}.md"
                if nid in existing_ids:
                    result.skipped_existing += 1
                else:
                    if not dry_run:
                        _write_imported_note(
                            vault_resolved,
                            note_id=nid,
                            rel_posix=rel,
                            title="Imported Claude Code Global Rules",
                            body=stripped,
                            tier="profile",
                            kind="profile",
                            project=None,
                            tags=["profile", "claude", "bootstrap"],
                            today_str=today_str,
                            pinned=True,
                        )
                    existing_ids.add(nid)
                    result.imported_profile.append(ImportedItem("claude", "profile", None, "Imported Claude Code Global Rules", rel))

        # 1b. Per-project curated memories & recent session JSONLs
        projects_dir = claude_dir / "projects"
        if projects_dir.is_dir():
            for pdir in sorted(projects_dir.iterdir()):
                if not pdir.is_dir():
                    continue

                jsonls = sorted(pdir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
                inferred_proj: str | None = None
                for jf in jsonls[:15]:
                    digest = _parse_claude_jsonl_session(jf, cutoff=cutoff, home=home)
                    if digest:
                        inferred_proj = inferred_proj or digest.project
                        all_sessions.append(digest)

                if not inferred_proj:
                    inferred_proj = _project_slug_from_claude_dirname(pdir.name)

                # Curated memory/*.md files
                mem_dir = pdir / "memory"
                if mem_dir.is_dir() and inferred_proj:
                    md_files = sorted(mem_dir.glob("*.md"))
                    non_index = [f for f in md_files if f.name.lower() != "memory.md"]
                    candidates = non_index if non_index else md_files
                    for mf in candidates:
                        raw_mem = mf.read_text(encoding="utf-8", errors="replace")
                        meta, body = _strip_frontmatter(raw_mem)
                        body = sanitize_secrets(body)
                        if len(body) < 15:
                            continue
                        mem_type = str(meta.get("type") or "").strip().lower()
                        title = str(meta.get("name") or mf.stem.replace("_", " ").replace("-", " ").title()).strip()
                        slug = slugify(f"{inferred_proj}-{mf.stem}", max_len=56)
                        nid = f"claude-mem-{slug}"

                        if nid in existing_ids:
                            result.skipped_existing += 1
                            continue

                        if mem_type == "user":
                            rel = f"profile/{nid}.md"
                            if not dry_run:
                                _write_imported_note(
                                    vault_resolved,
                                    note_id=nid,
                                    rel_posix=rel,
                                    title=title,
                                    body=body,
                                    tier="profile",
                                    kind="profile",
                                    project=None,
                                    tags=["profile", "claude", "bootstrap"],
                                    today_str=today_str,
                                    pinned=True,
                                )
                            result.imported_profile.append(ImportedItem("claude", "profile", None, title, rel))
                        else:
                            kind = "rule" if mem_type == "feedback" else "note"
                            rel = f"projects/{inferred_proj}/long/{nid}.md"
                            if not dry_run:
                                _write_imported_note(
                                    vault_resolved,
                                    note_id=nid,
                                    rel_posix=rel,
                                    title=title,
                                    body=body,
                                    tier="long",
                                    kind=kind,
                                    project=inferred_proj,
                                    tags=["claude", "bootstrap", mem_type or "memory"],
                                    today_str=today_str,
                                )
                            result.imported_long.append(ImportedItem("claude", "long", inferred_proj, title, rel))
                        existing_ids.add(nid)

    # --- 2. CODEX ---
    if codex_dir.is_dir():
        result.detected_agents.append("codex")

        for instr_name in ("AGENTS.md", "instructions.md"):
            instr_file = codex_dir / instr_name
            if instr_file.is_file():
                raw_instr = instr_file.read_text(encoding="utf-8", errors="replace")
                stripped = _MANAGED_BLOCK_RE.sub("", raw_instr).strip()
                stripped = sanitize_secrets(stripped)
                if len(stripped) >= 20:
                    nid = "imported-codex-global-rules"
                    rel = f"profile/{nid}.md"
                    if nid in existing_ids:
                        result.skipped_existing += 1
                    else:
                        if not dry_run:
                            _write_imported_note(
                                vault_resolved,
                                note_id=nid,
                                rel_posix=rel,
                                title="Imported Codex Global Rules",
                                body=stripped,
                                tier="profile",
                                kind="profile",
                                project=None,
                                tags=["profile", "codex", "bootstrap"],
                                today_str=today_str,
                                pinned=True,
                            )
                        existing_ids.add(nid)
                        result.imported_profile.append(ImportedItem("codex", "profile", None, "Imported Codex Global Rules", rel))
                    break

        codex_sessions, codex_curated = _discover_codex_sessions(codex_dir, cutoff=cutoff, home=home)
        all_sessions.extend(codex_sessions)

        for nid, title, body in codex_curated:
            if nid in existing_ids:
                result.skipped_existing += 1
                continue
            rel = f"projects/_general/long/{nid}.md"
            if not dry_run:
                _write_imported_note(
                    vault_resolved,
                    note_id=nid,
                    rel_posix=rel,
                    title=title,
                    body=body,
                    tier="long",
                    kind="note",
                    project="_general",
                    tags=["codex", "bootstrap"],
                    today_str=today_str,
                )
            existing_ids.add(nid)
            result.imported_long.append(ImportedItem("codex", "long", "_general", title, rel))

    # --- 3. ANTIGRAVITY ---
    if any(d.is_dir() for d in antigravity_dirs):
        result.detected_agents.append("antigravity")
        ag_sessions, ag_curated = _discover_antigravity(antigravity_dirs, cutoff=cutoff, home=home)
        all_sessions.extend(ag_sessions)

        for nid, title, body in ag_curated:
            if nid in existing_ids:
                result.skipped_existing += 1
                continue
            rel = f"projects/_general/long/{nid}.md"
            if not dry_run:
                _write_imported_note(
                    vault_resolved,
                    note_id=nid,
                    rel_posix=rel,
                    title=title,
                    body=body,
                    tier="long",
                    kind="note",
                    project="_general",
                    tags=["antigravity", "bootstrap", "knowledge"],
                    today_str=today_str,
                )
            existing_ids.add(nid)
            result.imported_long.append(ImportedItem("antigravity", "long", "_general", title, rel))

    # --- 4. GROUP RECENT SESSIONS BY PROJECT -> SHORT-TERM DIGESTS ---
    by_project: dict[str, list[SessionDigest]] = {}
    for sess in all_sessions:
        by_project.setdefault(sess.project, []).append(sess)

    for proj, sess_list in sorted(by_project.items()):
        sess_sorted = sorted(sess_list, key=lambda s: s.updated_at, reverse=True)[:MAX_SESSIONS_PER_PROJECT]
        nid = f"bootstrap-recent-sessions-{proj}"
        rel = f"projects/{proj}/short/{today_str}-bootstrap-recent-sessions.md"

        if nid in existing_ids:
            result.skipped_existing += 1
            continue

        agents_used = sorted({s.agent for s in sess_sorted})
        branches = sorted({s.branch for s in sess_sorted if s.branch and s.branch != "HEAD"})

        lines: list[str] = [
            f"Consolidated cold-start digest of {len(sess_sorted)} recent session(s) "
            f"(last {days} days) across **{', '.join(agents_used)}**.",
        ]
        if branches:
            lines.append(f"\n**Active branches:** {', '.join(f'`{b}`' for b in branches[:5])}")

        lines.append("\n## Recent Sessions")
        for s in sess_sorted:
            d_str = s.updated_at.date().isoformat()
            b_info = f" (`{s.branch}`)" if s.branch else ""
            lines.append(f"\n### [{d_str}] {s.title} — *{s.agent}*{b_info}")
            for p in s.prompts:
                lines.append(f"- {p}")
            if s.files_touched:
                files_inline = ", ".join(f"`{f}`" for f in s.files_touched[:6])
                lines.append(f"- **Files touched:** {files_inline}")

        title = f"Recent Activity Digest — {proj}"
        if not dry_run:
            _write_imported_note(
                vault_resolved,
                note_id=nid,
                rel_posix=rel,
                title=title,
                body="\n".join(lines),
                tier="short",
                kind="session",
                project=proj,
                tags=["bootstrap", "session", *agents_used],
                today_str=today_str,
                ttl_days=ttl_days,
            )
        existing_ids.add(nid)
        result.imported_short.append(ImportedItem("+".join(agents_used), "short", proj, title, rel))

    # --- 5. CONSOLIDATE & INDEX ---
    if not dry_run:
        total_imported = len(result.imported_profile) + len(result.imported_long) + len(result.imported_short)
        if total_imported > 0:
            append_log_entries(
                vault_resolved,
                [
                    f"## [{today_str}] bootstrap | Imported {len(result.imported_profile)} profile, "
                    f"{len(result.imported_long)} long, {len(result.imported_short)} short project digest(s) "
                    f"from {', '.join(result.detected_agents) or 'none'}"
                ],
            )
        cons = consolidate_vault(
            vault_resolved,
            dry_run=False,
            auto_commit=auto_commit,
            today=ref_now.date(),
        )
        result.indexed_notes = cons.indexed_notes
        result.committed = cons.committed

    return result
