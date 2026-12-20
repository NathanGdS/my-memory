"""Project overview cards (long/overview.md) and rolling Git activity snapshots (short/recent-activity.md)."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from my_memory.config import DEFAULT_TTL_DAYS
from my_memory.handoff import read_handoff
from my_memory.index import upsert_note
from my_memory.models import Note, add_days_iso, parse_markdown_note, slugify

_REPO_LINE_RE = re.compile(r"(?im)^\s*(?:-\s*)?\*\*Repo(?:\s+Path)?:\*\*\s*`?([^`\r\n]+)`?")
_STACK_LINE_RE = re.compile(r"(?im)^\s*(?:-\s*)?\*\*Stack:\*\*\s*(.+)$")
_STACK_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#.-]*")
_TOML_DESC_RE = re.compile(r'(?m)^\s*description\s*=\s*"([^"\r\n]+)"')
_GIT_TIMEOUT_SECONDS = 3


@dataclass
class ProjectSummary:
    """Compact summary of a project in the vault for global briefings."""

    project: str
    repo_path: str | None = None
    summary: str = ""
    has_open_handoff: bool = False
    handoff_updated_at: str = ""
    last_activity: str = ""


def overview_file_path(vault_dir: Path, project: str) -> Path:
    proj_slug = slugify(project, max_len=48)
    return vault_dir.resolve() / "projects" / proj_slug / "long" / "overview.md"


def recent_activity_file_path(vault_dir: Path, project: str) -> Path:
    proj_slug = slugify(project, max_len=48)
    return vault_dir.resolve() / "projects" / proj_slug / "short" / "recent-activity.md"


def extract_repo_path(body: str) -> str | None:
    """Extract the local repo path from a project overview note body, if present."""
    m = _REPO_LINE_RE.search(body or "")
    if not m:
        return None
    val = m.group(1).strip().strip("`").strip()
    return val or None


def _first_readme_summary(workspace_path: Path) -> str:
    for name in ("README.md", "readme.md", "README.txt"):
        readme = workspace_path / name
        if not readme.is_file():
            continue
        try:
            text = readme.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for para in re.split(r"\r?\n\s*\r?\n", text):
            cleaned_lines = [
                line.strip()
                for line in para.splitlines()
                if line.strip()
                and not line.strip().startswith("#")
                and not line.strip().startswith("![")
                and not line.strip().startswith("[![")
                and not line.strip().startswith("```")
                and not line.strip().startswith("<")
            ]
            if cleaned_lines:
                joined = " ".join(cleaned_lines)
                return joined[:260].rstrip()
    return ""


def detect_workspace_metadata(workspace_path: Path) -> dict[str, str]:
    """Detect lightweight project metadata (stack + description) from standard manifest/README files."""
    ws = workspace_path.expanduser().resolve()
    stack_items: list[str] = []
    description = ""

    pyproject = ws / "pyproject.toml"
    if pyproject.is_file():
        stack_items.append("Python")
        try:
            raw = pyproject.read_text(encoding="utf-8", errors="replace")
            m = _TOML_DESC_RE.search(raw)
            if m:
                description = m.group(1).strip()
        except OSError:
            pass

    pkg_json = ws / "package.json"
    if pkg_json.is_file():
        stack_items.append("TypeScript/JavaScript" if (ws / "tsconfig.json").is_file() else "JavaScript/Node")
        if not description:
            try:
                data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, dict) and isinstance(data.get("description"), str):
                    description = data["description"].strip()
            except (OSError, json.JSONDecodeError):
                pass

    if (ws / "Cargo.toml").is_file():
        stack_items.append("Rust")
        if not description:
            try:
                raw = (ws / "Cargo.toml").read_text(encoding="utf-8", errors="replace")
                m = _TOML_DESC_RE.search(raw)
                if m:
                    description = m.group(1).strip()
            except OSError:
                pass

    if (ws / "go.mod").is_file():
        stack_items.append("Go")

    if not any("Python" in s for s in stack_items) and (ws / "requirements.txt").is_file():
        stack_items.append("Python")

    if (
        (ws / "default.project.json").is_file()
        or (ws / "wally.toml").is_file()
        or (ws / "rokit.toml").is_file()
        or (ws / "aftman.toml").is_file()
        or any(ws.glob("*.rbxl"))
        or any(ws.glob("*.rbxlx"))
    ):
        stack_items.append("Roblox/Luau")

    if (ws / "ProjectSettings" / "ProjectVersion.txt").is_file() or any(ws.glob("*.csproj")):
        stack_items.append("Unity/C#")

    if (
        (ws / "Dockerfile").is_file()
        or (ws / "docker-compose.yml").is_file()
        or (ws / "compose.yml").is_file()
    ):
        stack_items.append("Docker")

    if not description:
        description = _first_readme_summary(ws)

    return {
        "repo_path": ws.as_posix(),
        "stack": ", ".join(stack_items) if stack_items else "",
        "description": description,
    }


def extract_project_stack_tokens(
    overview_note: Note | None,
    *,
    include_platform: bool = True,
) -> set[str]:
    """Extract normalized lowercase technology tokens from a project's overview.md and host OS."""
    tokens: set[str] = set()
    if include_platform:
        if sys.platform == "win32":
            tokens.update({"windows", "powershell"})
        elif sys.platform == "darwin":
            tokens.add("macos")
        elif sys.platform.startswith("linux"):
            tokens.add("linux")

    if overview_note is None:
        return tokens

    for tag in overview_note.tags:
        tok = slugify(tag, max_len=32)
        if tok and tok not in ("overview", "project-context", "note"):
            tokens.add(tok)

    m = _STACK_LINE_RE.search(overview_note.body or "")
    if m:
        raw_stack = m.group(1).lower()
        for piece in re.split(r"[,;/|()]+", raw_stack):
            cleaned = piece.strip()
            if not cleaned:
                continue
            full_slug = slugify(cleaned, max_len=32)
            if full_slug and full_slug != "note":
                tokens.add(full_slug)
            for word in _STACK_TOKEN_RE.findall(cleaned):
                w_slug = slugify(word, max_len=32)
                if len(w_slug) >= 2 and w_slug != "note":
                    tokens.add(w_slug)

    return tokens


def ensure_project_overview(
    vault_dir: Path,
    project: str,
    *,
    workspace_path: Path | None = None,
    today: dt.date | None = None,
) -> Note | None:
    """Create projects/<slug>/long/overview.md if missing, or backfill Repo Path if absent."""
    vault_resolved = vault_dir.resolve()
    proj_slug = slugify(project, max_len=48)
    fpath = overview_file_path(vault_resolved, proj_slug)
    rel_posix = f"projects/{proj_slug}/long/overview.md"
    ref_date = today or dt.date.today()
    date_str = ref_date.isoformat()

    ws_resolved: Path | None = None
    if workspace_path is not None:
        candidate = workspace_path.expanduser()
        if candidate.is_dir():
            ws_resolved = candidate.resolve()

    if fpath.is_file():
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        if ws_resolved is not None and not extract_repo_path(note.body):
            repo_line = f"- **Repo:** `{ws_resolved.as_posix()}`"
            lines = note.body.splitlines()
            if lines and lines[0].lstrip().startswith("# "):
                new_body = lines[0] + "\n\n" + repo_line + "\n" + "\n".join(lines[1:]).lstrip("\n")
            else:
                new_body = repo_line + "\n\n" + note.body
            note.body = new_body.strip()
            note.last_accessed = date_str
            fpath.write_text(note.to_markdown(), encoding="utf-8")
            upsert_note(vault_resolved, note)
        return note

    if ws_resolved is None:
        return None

    meta = detect_workspace_metadata(ws_resolved)
    body_lines = [
        f"- **Repo:** `{meta['repo_path']}`",
    ]
    if meta["stack"]:
        body_lines.append(f"- **Stack:** {meta['stack']}")
    if meta["description"]:
        body_lines.append(f"- **Summary:** {meta['description']}")

    note = Note(
        path=rel_posix,
        id=f"overview-{proj_slug}",
        title=f"Project Overview — {proj_slug}",
        tier="long",
        kind="overview",
        project=proj_slug,
        tags=["overview", "project-context"],
        created_at=date_str,
        last_accessed=date_str,
        expires_at=None,
        hits=0,
        pinned=True,
        supersedes=None,
        body="\n".join(body_lines),
    )
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(note.to_markdown(), encoding="utf-8")
    upsert_note(vault_resolved, note)
    return note


def _run_git_readonly(workspace_path: Path, args: list[str]) -> str | None:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=workspace_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
        if res.returncode != 0:
            return None
        return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def capture_workspace_activity(
    vault_dir: Path,
    project: str,
    workspace_path: Path,
    *,
    agent: str = "agent",
    today: dt.date | None = None,
) -> Note | None:
    """Capture a fast, rolling Git activity snapshot into projects/<slug>/short/recent-activity.md."""
    ws = workspace_path.expanduser()
    if not ws.is_dir():
        return None
    ws_resolved = ws.resolve()

    inside_git = _run_git_readonly(ws_resolved, ["rev-parse", "--is-inside-work-tree"])
    if inside_git != "true":
        return None

    branch = _run_git_readonly(ws_resolved, ["rev-parse", "--abbrev-ref", "HEAD"]) or "detached"
    log_out = _run_git_readonly(
        ws_resolved,
        ["log", "-n", "5", "--date=short", "--pretty=format:- %ad `%h` %s"],
    )
    status_out = _run_git_readonly(ws_resolved, ["status", "--short"])

    vault_resolved = vault_dir.resolve()
    proj_slug = slugify(project, max_len=48)
    fpath = recent_activity_file_path(vault_resolved, proj_slug)
    rel_posix = f"projects/{proj_slug}/short/recent-activity.md"

    ref_date = today or dt.date.today()
    date_str = ref_date.isoformat()
    now_stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    sections: list[str] = [
        f"- **Repo:** `{ws_resolved.as_posix()}`",
        f"- **Branch:** `{branch}`",
        f"- **Last Agent Session:** `{agent}` ({now_stamp})",
    ]
    if log_out:
        sections.append("\n## Recent Commits\n" + log_out)
    if status_out:
        dirty_lines = [line.strip() for line in status_out.splitlines() if line.strip()][:15]
        sections.append("\n## Working Tree Changes\n" + "\n".join(f"- `{line}`" for line in dirty_lines))
    else:
        sections.append("\n## Working Tree\nClean (no uncommitted changes).")

    existing_hits = 0
    existing_created = date_str
    if fpath.is_file():
        try:
            old = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
            existing_hits = old.hits
            existing_created = old.created_at or date_str
        except OSError:
            pass

    note = Note(
        path=rel_posix,
        id=f"recent-activity-{proj_slug}",
        title=f"Recent Activity — {proj_slug}",
        tier="short",
        kind="session",
        project=proj_slug,
        tags=["activity", "git", agent.strip().lower() or "agent"],
        created_at=existing_created,
        last_accessed=date_str,
        expires_at=add_days_iso(ref_date, DEFAULT_TTL_DAYS),
        hits=existing_hits,
        pinned=False,
        supersedes=None,
        body="\n".join(sections).strip(),
    )
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(note.to_markdown(), encoding="utf-8")
    upsert_note(vault_resolved, note)
    return note


def _compact_overview_summary(body: str) -> str:
    """Extract a concise one-line summary from an overview note body."""
    lines = body.strip().splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    summary_parts: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or _REPO_LINE_RE.match(s):
            continue
        cleaned = re.sub(r"^-\s*\*\*(?:Summary|Description):\*\*\s*", "", s, flags=re.IGNORECASE)
        cleaned = re.sub(r"^-\s*", "", cleaned)
        summary_parts.append(cleaned)
        if len(" ".join(summary_parts)) >= 140:
            break
    joined = " ".join(summary_parts)
    if len(joined) > 140:
        return joined[:137].rstrip() + "..."
    return joined


def list_project_summaries(vault_dir: Path) -> list[ProjectSummary]:
    """Return compact summaries for projects that have an overview, open handoff, or recent activity."""
    vault_resolved = vault_dir.resolve()
    projects_dir = vault_resolved / "projects"
    if not projects_dir.is_dir():
        return []

    summaries: list[ProjectSummary] = []
    for proj_dir in sorted(projects_dir.iterdir()):
        if not proj_dir.is_dir() or proj_dir.name.startswith("."):
            continue
        proj_slug = proj_dir.name
        ov_path = proj_dir / "long" / "overview.md"
        act_path = proj_dir / "short" / "recent-activity.md"
        handoff = read_handoff(vault_resolved, proj_slug)

        has_open_handoff = handoff.exists and handoff.status == "open"
        if not ov_path.is_file() and not act_path.is_file() and not has_open_handoff:
            continue

        repo_path: str | None = None
        summary = ""
        last_activity = ""

        if ov_path.is_file():
            try:
                ov_note = parse_markdown_note(
                    ov_path.read_text(encoding="utf-8"),
                    f"projects/{proj_slug}/long/overview.md",
                )
                repo_path = extract_repo_path(ov_note.body)
                summary = _compact_overview_summary(ov_note.body)
                last_activity = ov_note.last_accessed
            except OSError:
                pass

        if act_path.is_file():
            try:
                act_note = parse_markdown_note(
                    act_path.read_text(encoding="utf-8"),
                    f"projects/{proj_slug}/short/recent-activity.md",
                )
                if not repo_path:
                    repo_path = extract_repo_path(act_note.body)
                if act_note.last_accessed > last_activity:
                    last_activity = act_note.last_accessed
            except OSError:
                pass

        if has_open_handoff and handoff.updated_at > last_activity:
            last_activity = handoff.updated_at

        summaries.append(
            ProjectSummary(
                project=proj_slug,
                repo_path=repo_path,
                summary=summary,
                has_open_handoff=has_open_handoff,
                handoff_updated_at=handoff.updated_at if has_open_handoff else "",
                last_activity=last_activity,
            )
        )

    # Sort: open handoffs first, then most recently active, then alphabetically
    summaries.sort(key=lambda s: (not s.has_open_handoff, -(int(s.last_activity.replace("-", "") or "0") if s.last_activity[:4].isdigit() else 0), s.project))
    return summaries
