"""Lightweight session-start briefing generator (~3.5k chars budget)."""

from __future__ import annotations

from pathlib import Path

from my_memory.config import DEFAULT_PROJECT
from my_memory.handoff import read_handoff
from my_memory.models import Note, parse_markdown_note, slugify
from my_memory.project_context import extract_project_stack_tokens, list_project_summaries
from my_memory.vault import is_placeholder_profile_note, list_note_files

DEFAULT_BRIEFING_MAX_CHARS = 3500
_GUARDRAILS_MAX_ITEMS = 12
_GUARDRAILS_MAX_CHARS = 1200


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


def _compact_block(body: str, limit: int) -> str:
    content = _strip_heading(body)
    if len(content) <= limit:
        return content
    return content[: limit - 3].rstrip() + "..."


def build_briefing(
    vault_dir: Path,
    *,
    project: str | None = None,
    max_chars: int = DEFAULT_BRIEFING_MAX_CHARS,
) -> str:
    """Build a compact session-start briefing: project overview + handoff + recent activity + profile + index."""
    vault_resolved = vault_dir.resolve()
    proj_slug = slugify(project, max_len=48) if project else None

    profile_notes: list[Note] = []
    global_frictions: list[Note] = []
    tech_frictions: list[Note] = []
    project_frictions: list[Note] = []
    overview_note: Note | None = None
    activity_note: Note | None = None
    pinned_notes: list[Note] = []
    long_notes: list[Note] = []
    short_notes: list[Note] = []

    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        if note.tier == "archive" or note.status != "active":
            continue
        if note.tier == "profile":
            if note.kind == "friction":
                global_frictions.append(note)
            elif not is_placeholder_profile_note(note):
                profile_notes.append(note)
        elif note.tier == "tech":
            if note.kind == "friction":
                tech_frictions.append(note)
        else:
            if proj_slug and note.project != proj_slug:
                continue
            if proj_slug and rel_posix == f"projects/{proj_slug}/long/overview.md":
                overview_note = note
                continue
            if proj_slug and rel_posix == f"projects/{proj_slug}/short/recent-activity.md":
                activity_note = note
                continue
            if note.kind == "friction":
                if proj_slug:
                    project_frictions.append(note)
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

    # 1. Project Overview (inline, highest priority for project sessions)
    if proj_slug and overview_note is not None:
        ov_text = _compact_block(overview_note.body, 650)
        if ov_text:
            sections.append(f"## Project Overview (`{overview_note.path}`)\n{ov_text}")

    # 2. Open Handoff for active project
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

    # 2b. Guardrails (Learned from Frustrations) — high priority so they are never truncated away
    matched_tech_frictions: list[Note] = []
    if proj_slug and tech_frictions:
        stack_tokens = extract_project_stack_tokens(overview_note, include_platform=True)
        for tn in tech_frictions:
            if not tn.stack or "general" in tn.stack or (set(tn.stack) & stack_tokens):
                matched_tech_frictions.append(tn)

    active_guardrails = [*global_frictions, *matched_tech_frictions, *project_frictions]
    if active_guardrails:
        active_guardrails.sort(
            key=lambda n: (
                -int(n.recurrence or 1),
                -int(n.pinned),
                -(int(n.last_accessed.replace("-", "") or "0") if n.last_accessed[:4].isdigit() else 0),
                n.path,
            )
        )
        g_lines = ["## Guardrails (Learned from Frustrations)"]
        used_chars = len(g_lines[0])
        shown = 0
        for gn in active_guardrails[:_GUARDRAILS_MAX_ITEMS]:
            cat = gn.category or "other"
            label = f"tech/{gn.stack[0]}" if (gn.tier == "tech" and gn.stack) else cat
            rec_badge = f" (x{gn.recurrence})" if gn.recurrence and gn.recurrence > 1 else ""
            prev_text = (gn.prevention or _strip_heading(gn.body).splitlines()[0] if _strip_heading(gn.body) else gn.title).strip()
            if len(prev_text) > 160:
                prev_text = prev_text[:157].rstrip() + "..."
            line = f"- [{label}]{rec_badge} {prev_text} (`{gn.path}`)"
            if shown > 0 and used_chars + len(line) + 1 > _GUARDRAILS_MAX_CHARS:
                break
            g_lines.append(line)
            used_chars += len(line) + 1
            shown += 1
        remaining = len(active_guardrails) - shown
        if remaining > 0:
            g_lines.append(f"_+{remaining} more guardrail(s) available via `memory_search`._")
        sections.append("\n".join(g_lines))

    # 3. Recent Git / Session Activity (inline for project sessions)
    if proj_slug and activity_note is not None:
        act_text = _compact_block(activity_note.body, 650)
        if act_text:
            sections.append(f"## Recent Activity (`{activity_note.path}`)\n{act_text}")

    # 4. Known Projects map (for global sessions without a specific project)
    if not proj_slug:
        proj_summaries = list_project_summaries(vault_resolved)
        if proj_summaries:
            p_lines = ["## Known Projects"]
            for ps in proj_summaries[:12]:
                bits: list[str] = [f"**{ps.project}**"]
                if ps.repo_path:
                    bits.append(f"`{ps.repo_path}`")
                if ps.has_open_handoff:
                    bits.append("[OPEN HANDOFF]")
                if ps.summary:
                    bits.append(f"— {ps.summary}")
                p_lines.append("- " + " ".join(bits))
            sections.append("\n".join(p_lines))

    # 5. Global Profile (non-placeholder rules/preferences)
    if profile_notes:
        prof_lines = ["## Profile (Global)"]
        for n in sorted(profile_notes, key=lambda x: x.path):
            content = _strip_heading(n.body)
            compact = " ".join(line.strip() for line in content.splitlines() if line.strip())
            if len(compact) > 220:
                compact = compact[:217].rstrip() + "..."
            prof_lines.append(f"- **{n.title}** (`{n.path}`): {compact}")
        sections.append("\n".join(prof_lines))

    # 6. Pinned + Long + Short titles (map only; agent uses memory_search/memory_read for details)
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
