"""Sync global profile/ notes into agent instruction files (e.g., ~/.claude/CLAUDE.md)."""

from __future__ import annotations

import re
from pathlib import Path

from my_memory.models import parse_markdown_note
from my_memory.vault import list_note_files

START_MARKER = "<!-- my-memory:profile:start -->"
END_MARKER = "<!-- my-memory:profile:end -->"
_BLOCK_RE = re.compile(
    rf"{re.escape(START_MARKER)}.*?{re.escape(END_MARKER)}",
    re.DOTALL,
)

_AGENT_MEMORY_RULE = (
    "- At session start in a project, call `memory_briefing(project)`.\n"
    "- Before assuming project context or debugging a recurring issue, call `memory_search(query, project)`.\n"
    "- When you uncover a gotcha, make an architectural decision, or switch agents, "
    "persist it with `memory_save(...)` or `memory_handoff(...)`."
)


def render_profile_block(vault_dir: Path) -> str:
    """Render a managed Markdown block summarizing vault/profile/*.md + memory usage instructions."""
    vault_resolved = vault_dir.resolve()
    lines: list[str] = [
        START_MARKER,
        "## Global Memory Profile (`my-memory`)",
        "",
        "### How to Use MCP Memory",
        _AGENT_MEMORY_RULE,
        "",
    ]

    profile_files = [
        p for p in list_note_files(vault_resolved) if p.relative_to(vault_resolved).parts[0] == "profile"
    ]
    for fpath in sorted(profile_files):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        body_lines = note.body.strip().splitlines()
        if body_lines and body_lines[0].lstrip().startswith("# "):
            body_lines = body_lines[1:]
        content = "\n".join(body_lines).strip()
        if content:
            lines.append(f"### {note.title}")
            lines.append(content)
            lines.append("")

    lines.append(END_MARKER)
    return "\n".join(lines).rstrip() + "\n"


def apply_profile_to_file(vault_dir: Path, target_file: Path) -> dict[str, object]:
    """Idempotently insert or replace the managed my-memory profile block in target_file."""
    target_file = target_file.expanduser().resolve()
    target_file.parent.mkdir(parents=True, exist_ok=True)
    block = render_profile_block(vault_dir).rstrip("\n")

    if target_file.is_file():
        existing = target_file.read_text(encoding="utf-8")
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
