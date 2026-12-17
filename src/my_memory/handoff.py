"""Cross-agent handoff management (projects/<project>/handoff.md)."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from my_memory.consolidate import append_log_entries
from my_memory.models import slugify

_FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass
class Handoff:
    """Represents a project's handoff.md state."""

    project: str
    path: str
    exists: bool
    status: str = "none"  # none | open | claimed
    from_agent: str = ""
    claimed_by: str | None = None
    updated_at: str = ""
    summary: str = ""
    next_steps: str = ""
    raw_body: str = ""


def handoff_file_path(vault_dir: Path, project: str) -> Path:
    proj_slug = slugify(project, max_len=48)
    return vault_dir.resolve() / "projects" / proj_slug / "handoff.md"


def _extract_section(body: str, heading: str) -> str:
    pattern = re.compile(
        rf"^##\s+{re.escape(heading)}\s*\r?\n(.*?)(?=^##\s+|\Z)",
        re.MULTILINE | re.DOTALL | re.IGNORECASE,
    )
    m = pattern.search(body)
    return m.group(1).strip() if m else ""


def read_handoff(vault_dir: Path, project: str) -> Handoff:
    """Read projects/<project>/handoff.md if it exists."""
    proj_slug = slugify(project, max_len=48)
    fpath = handoff_file_path(vault_dir, proj_slug)
    rel_posix = f"projects/{proj_slug}/handoff.md"
    if not fpath.is_file():
        return Handoff(project=proj_slug, path=rel_posix, exists=False)

    raw = fpath.read_text(encoding="utf-8")
    meta: dict[str, Any] = {}
    body = raw
    m = _FM_RE.match(raw)
    if m:
        loaded = yaml.safe_load(m.group(1))
        if isinstance(loaded, dict):
            meta = loaded
        body = raw[m.end() :].lstrip("\r\n")

    updated_val = meta.get("updated_at")
    if isinstance(updated_val, (dt.date, dt.datetime)):
        updated_str = updated_val.isoformat()[:10]
    else:
        updated_str = str(updated_val or "")

    return Handoff(
        project=proj_slug,
        path=rel_posix,
        exists=True,
        status=str(meta.get("status") or "open").strip().lower(),
        from_agent=str(meta.get("from_agent") or "").strip(),
        claimed_by=(str(meta["claimed_by"]).strip() if meta.get("claimed_by") else None),
        updated_at=updated_str,
        summary=_extract_section(body, "Summary"),
        next_steps=_extract_section(body, "Next Steps"),
        raw_body=body.strip(),
    )


def _render_handoff(h: Handoff) -> str:
    meta: dict[str, Any] = {
        "project": h.project,
        "from_agent": h.from_agent or "unknown",
        "updated_at": h.updated_at,
        "status": h.status,
        "claimed_by": h.claimed_by,
    }
    yaml_block = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    summary = h.summary.strip() or "_No summary provided._"
    next_steps = h.next_steps.strip() or "_No next steps provided._"
    return (
        f"---\n{yaml_block}\n---\n\n"
        f"# Handoff — {h.project}\n\n"
        f"## Summary\n\n{summary}\n\n"
        f"## Next Steps\n\n{next_steps}\n"
    )


def write_handoff(
    vault_dir: Path,
    project: str,
    *,
    summary: str,
    next_steps: str = "",
    from_agent: str = "agent",
    today: dt.date | None = None,
) -> Handoff:
    """Create or overwrite an open handoff.md for a project."""
    proj_slug = slugify(project, max_len=48)
    fpath = handoff_file_path(vault_dir, proj_slug)
    fpath.parent.mkdir(parents=True, exist_ok=True)

    date_str = (today or dt.date.today()).isoformat()
    rel_posix = f"projects/{proj_slug}/handoff.md"
    h = Handoff(
        project=proj_slug,
        path=rel_posix,
        exists=True,
        status="open",
        from_agent=from_agent.strip() or "agent",
        claimed_by=None,
        updated_at=date_str,
        summary=summary.strip(),
        next_steps=next_steps.strip(),
    )
    rendered = _render_handoff(h)
    fpath.write_text(rendered, encoding="utf-8")
    h.raw_body = rendered.split("---", 2)[-1].strip()
    append_log_entries(
        vault_dir.resolve(),
        [f"## [{date_str}] handoff-open | {proj_slug} (from {h.from_agent})"],
    )
    return h


def claim_handoff(
    vault_dir: Path,
    project: str,
    *,
    claimed_by: str = "agent",
    today: dt.date | None = None,
) -> Handoff:
    """Mark an existing handoff.md as claimed by the taking agent."""
    current = read_handoff(vault_dir, project)
    if not current.exists:
        raise FileNotFoundError(f"No handoff.md found for project '{current.project}'")

    date_str = (today or dt.date.today()).isoformat()
    current.status = "claimed"
    current.claimed_by = claimed_by.strip() or "agent"
    current.updated_at = date_str

    fpath = handoff_file_path(vault_dir, current.project)
    rendered = _render_handoff(current)
    fpath.write_text(rendered, encoding="utf-8")
    current.raw_body = rendered.split("---", 2)[-1].strip()
    append_log_entries(
        vault_dir.resolve(),
        [f"## [{date_str}] handoff-claim | {current.project} (by {current.claimed_by})"],
    )
    return current
