"""Lightweight session-start briefing generator (~2k chars budget)."""

from __future__ import annotations

from pathlib import Path

from my_memory.config import DEFAULT_PROJECT
from my_memory.handoff import read_handoff
from my_memory.models import Note, parse_markdown_note, slugify
from my_memory.vault import list_note_files

DEFAULT_BRIEFING_MAX_CHARS = 2500


def _strip_heading(body: str) -> str:
    lines = body.strip().splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 20:
        return text[:limit]
    return text[: limit - 19].rstrip() + "\n... [truncated]"


def build_briefing(
    vault_dir: Path,
    *,
    project: str | None = None,
    max_chars: int = DEFAULT_BRIEFING_MAX_CHARS,
) -> str:
    """Build a compact session-start briefing: profile/ + open handoff + pinned/long/short index."""
    vault_resolved = vault_dir.resolve()
    proj_slug = slugify(project, max_len=48) if project else None

    profile_notes: list[Note] = []
    pinned_notes: list[Note] = []
    long_notes: list[Note] = []
    short_notes: list[Note] = []

    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        if note.tier == "profile":
            profile_notes.append(note)
        elif note.tier == "archive":
            continue
        else:
            if proj_slug and note.project != proj_slug:
                continue
            if note.pinned:
                pinned_notes.append(note)
            elif note.tier == "long":
                long_notes.append(note)
            elif note.tier == "short":
                short_notes.append(note)

    sections: list[str] = []
    header = f"# Memory Briefing ({proj_slug})" if proj_slug else "# Memory Briefing (Global)"
    sections.append(header)

    # 1. Global profile
    if profile_notes:
        prof_lines = ["## Profile (Global)"]
        for n in sorted(profile_notes, key=lambda x: x.path):
            content = _strip_heading(n.body)
            compact = " ".join(line.strip() for line in content.splitlines() if line.strip())
            if len(compact) > 220:
                compact = compact[:217].rstrip() + "..."
            prof_lines.append(f"- **{n.title}** (`{n.path}`): {compact}")
        sections.append("\n".join(prof_lines))

    # 2. Open handoff for project
    target_proj = proj_slug or DEFAULT_PROJECT
    handoff = read_handoff(vault_resolved, target_proj)
    if handoff.exists and handoff.status == "open":
        h_lines = [
            f"## Open Handoff (`{handoff.project}` — from {handoff.from_agent}, {handoff.updated_at})",
        ]
        if handoff.summary:
            h_lines.append(f"**Summary:** {handoff.summary}")
        if handoff.next_steps:
            h_lines.append(f"**Next Steps:** {handoff.next_steps}")
        sections.append("\n".join(h_lines))

    # 3. Pinned + Long + Short titles (map only; agent uses memory_search/memory_read for details)
    map_lines: list[str] = []
    if pinned_notes:
        map_lines.append("## Pinned Notes")
        for n in sorted(pinned_notes, key=lambda x: (-x.hits, x.path))[:8]:
            map_lines.append(f"- [{n.title}] (`{n.path}`, {n.tier}/{n.kind})")

    if long_notes:
        map_lines.append("## Long-term Memory")
        for n in sorted(long_notes, key=lambda x: (-x.hits, x.path))[:12]:
            map_lines.append(f"- [{n.title}] (`{n.path}`, {n.kind}, hits={n.hits})")

    if short_notes:
        map_lines.append("## Active Short-term Memory")
        for n in sorted(short_notes, key=lambda x: (-x.hits, x.expires_at or "9999"))[:10]:
            exp = f", exp={n.expires_at}" if n.expires_at else ""
            map_lines.append(f"- [{n.title}] (`{n.path}`, {n.kind}, hits={n.hits}{exp})")

    if map_lines:
        sections.append("\n".join(map_lines))

    sections.append(
        "_Use `memory_search(query, project)` for on-demand recall and `memory_read(path)` to read a full note._"
    )

    full_text = "\n\n".join(sections).strip() + "\n"
    return _truncate(full_text, max_chars)
