"""Sync global profile/ notes and mandatory memory triggers into agent instruction files."""

from __future__ import annotations

import re
from pathlib import Path

from my_memory.models import parse_markdown_note
from my_memory.vault import is_placeholder_profile_note, list_note_files

START_MARKER = "<!-- my-memory:profile:start -->"
END_MARKER = "<!-- my-memory:profile:end -->"
_BLOCK_RE = re.compile(
    rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}",
    re.DOTALL,
)

_AGENT_MEMORY_RULE = (
    "- **Language for Memory Persistence:** Write all persisted memory notes, guardrails, prevention rules, and handoffs "
    "in **concise English** to save tokens and maximize LLM recall accuracy.\n"
    "- **Automatic Frustration Learning (`memory_record_friction`):** Whenever the user shows frustration, impatience, "
    "rejects output, repeats a correction, or flags an omission, wasted work, unwanted autonomous action, or poor style:\n"
    "  1. Fix the immediate issue first.\n"
    "  2. Immediately call `memory_record_friction(title, category, what_happened, root_cause, prevention, "
    "scope=\"auto\", project=..., stack=...)` using one of `planning | execution | autonomy | workflow | tooling | "
    "tech | communication | design | other`, without interrupting the user with a questionnaire.\n"
    "  3. Add one discreet line at the end of your reply using the returned `notice`.\n"
    "- **Immediate Save on Preferences / Rules (`always` / `never` / corrections):** Whenever the user states a "
    "standing preference, workflow rule, correction, or says \"always do X\", \"never do Y\", or \"remember that...\", "
    "**IMMEDIATELY** call `memory_save` in the same turn without waiting to be asked:\n"
    "  - Cross-project / personal preference -> `tier=\"profile\"`, `kind=\"rule\"`, `pinned=True`\n"
    "  - Project-specific rule or architectural decision -> `tier=\"long\"`, `kind=\"rule\"` (or `\"decision\"`), `project=\"<repo-name>\"`\n"
    "- **Conflicting / Revoked Rules (`memory_forget` / `supersedes`):** Whenever the user changes their mind, "
    "reverses a previous prohibition, or explicitly revokes a rule/guardrail, pass `supersedes=\"<old-path>\"` to "
    "`memory_save` (or `memory_record_friction`) or call `memory_forget(path, reason=...)` to archive the obsolete note. "
    "Always inspect `possible_conflicts` returned by `memory_save` / `memory_record_friction` and resolve real contradictions.\n"
    "- **Gotcha / Bug Fix Capture:** When you uncover a non-obvious root cause or environment quirk, save it via "
    "`memory_save(..., tier=\"short\", kind=\"gotcha\", project=\"<repo-name>\")`.\n"
    "- **Work Continuity & Handoff:** After completing a meaningful feature/fix or when pausing unfinished work, "
    "call `memory_handoff(project, action=\"write\", summary=..., next_steps=..., from_agent=...)` so another agent "
    "can resume immediately with full context.\n"
    "- **Recall Before Guessing:** Call `memory_briefing(project)` at session start (if not already injected by hook) "
    "and `memory_search(query, project)` before assuming project context or debugging a recurring error.\n"
    "- **Shared Source of Truth:** Always persist durable rules in `my-memory` (`memory_save` / `memory_record_friction`) "
    "rather than agent-isolated local memory so Claude Code, Codex, and Antigravity stay synchronized."
)


def _normalize_ws(text: str) -> str:
    return " ".join(text.split()).lower()


def _is_already_present_outside(content: str, existing_outside: str) -> bool:
    """Return True if a profile note's content already exists in the unmanaged part of target_file."""
    if not existing_outside.strip():
        return False
    norm_content = _normalize_ws(content)
    if not norm_content:
        return True
    norm_outside = _normalize_ws(existing_outside)
    if norm_content in norm_outside:
        return True
    # Also handle minor header/formatting differences: if >=80% of non-trivial lines match verbatim
    content_lines = [
        _normalize_ws(line)
        for line in content.splitlines()
        if len(_normalize_ws(line)) >= 12
    ]
    if len(content_lines) >= 3:
        matched = sum(1 for line in content_lines if line in norm_outside)
        if matched / len(content_lines) >= 0.8:
            return True
    return False


def render_profile_block(vault_dir: Path, *, existing_outside: str = "") -> str:
    """Render a managed Markdown block summarizing vault/profile/*.md + mandatory memory triggers."""
    vault_resolved = vault_dir.resolve()
    lines: list[str] = [
        START_MARKER,
        "## Global Memory Profile (`my-memory`)",
        "",
        "### Mandatory Memory Triggers",
        _AGENT_MEMORY_RULE,
        "",
    ]

    if vault_resolved.exists():
        profile_files = [
            p for p in list_note_files(vault_resolved) if p.relative_to(vault_resolved).parts[0] == "profile"
        ]
        guardrail_notes = []
        regular_notes = []
        for fpath in sorted(profile_files):
            rel_posix = fpath.relative_to(vault_resolved).as_posix()
            note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
            if note.tier == "archive" or note.status != "active":
                continue
            if is_placeholder_profile_note(note):
                continue
            if note.kind == "friction":
                guardrail_notes.append(note)
            else:
                regular_notes.append(note)

        if guardrail_notes:
            guardrail_notes.sort(key=lambda n: (-int(n.recurrence or 1), n.path))
            g_bullets: list[str] = []
            for gn in guardrail_notes:
                prev = (gn.prevention or gn.title).strip()
                if _is_already_present_outside(prev, existing_outside):
                    continue
                cat = gn.category or "other"
                rec = f" (x{gn.recurrence})" if gn.recurrence and gn.recurrence > 1 else ""
                g_bullets.append(f"- [{cat}]{rec} {prev}")
            if g_bullets:
                lines.append("### Guardrails (Past Frustrations)")
                lines.extend(g_bullets)
                lines.append("")

        for note in regular_notes:
            body_lines = note.body.strip().splitlines()
            if body_lines and body_lines[0].lstrip().startswith("# "):
                body_lines = body_lines[1:]
            content = "\n".join(body_lines).strip()
            if not content:
                continue
            if _is_already_present_outside(content, existing_outside):
                continue
            lines.append(f"### {note.title}")
            lines.append(content)
            lines.append("")

    lines.append(END_MARKER)
    return "\n".join(lines).rstrip() + "\n"


def apply_profile_to_file(vault_dir: Path, target_file: Path) -> dict[str, object]:
    """Idempotently insert or replace the managed my-memory profile block in target_file."""
    target_file = target_file.expanduser().resolve()
    target_file.parent.mkdir(parents=True, exist_ok=True)

    existing = target_file.read_text(encoding="utf-8") if target_file.is_file() else ""
    existing_outside = _BLOCK_RE.sub("", existing) if existing else ""
    block = render_profile_block(vault_dir, existing_outside=existing_outside).rstrip("\n")

    if target_file.is_file():
        if _BLOCK_RE.search(existing):
            updated = _BLOCK_RE.sub(lambda _: block, existing, count=1)
            action = "updated"
        else:
            sep = "\n\n" if existing.strip() else ""
            updated = existing.rstrip() + sep + block + "\n"
            action = "appended"
    else:
        updated = block + "\n"
        action = "created"

    target_file.write_text(updated, encoding="utf-8")
    return {"target": str(target_file), "action": action}
