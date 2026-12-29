"""MCP stdio server exposing the 8 local memory tools for Claude Code, Antigravity, and Codex."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from mcp.types import ToolAnnotations

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ModuleNotFoundError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from my_memory.briefing import DEFAULT_BRIEFING_MAX_CHARS, build_briefing
from my_memory.config import DEFAULT_TTL_DAYS, FRICTION_CATEGORIES, resolve_vault_dir
from my_memory.consolidate import consolidate_vault
from my_memory.frictions import record_friction
from my_memory.handoff import claim_handoff, read_handoff, write_handoff
from my_memory.index import search_notes, upsert_note
from my_memory.lifecycle import forget_note, save_note_with_lifecycle
from my_memory.vault import init_vault, read_note


def _ensure_vault(vault_dir: Path) -> Path:
    if not vault_dir.exists():
        init_vault(vault_dir)
    return vault_dir


def build_mcp_server(vault_override: str | Path | None = None) -> _MCPServer:
    """Create and configure the MCP server with all 8 my-memory tools."""
    mcp = _MCPServer(
        "my-memory",
        instructions=(
            "Shared local memory across Claude Code, Codex, and Antigravity (Markdown + Git + SQLite FTS5).\n"
            "Write all memory notes, guardrails, prevention rules, and handoffs in concise English to save tokens.\n"
            "MANDATORY TRIGGERS — call these tools proactively WITHOUT waiting to be asked:\n"
            "1. FRUSTRATION LEARNING (HIGHEST PRIORITY): Whenever the user expresses frustration, impatience, "
            "rejects an output, repeats a correction, or points out an omission, wasted work, unwanted autonomous "
            "action, or wrong style:\n"
            "   - First resolve the immediate issue.\n"
            "   - Immediately call memory_record_friction(title, category, what_happened, root_cause, prevention, "
            "scope='auto', project=..., stack=...) in concise English without asking a questionnaire.\n"
            "   - Categories: planning | execution | autonomy | workflow | tooling | tech | communication | design | other.\n"
            "   - Append one discreet line at the end of your reply using the returned `notice`.\n"
            "2. IMMEDIATE RULE/PREFERENCE SAVE: Whenever the user states a standing preference, workflow habit, "
            "or says 'always do X', 'never do Y', or 'remember that...', IMMEDIATELY call memory_save:\n"
            "   - Cross-project / personal rule -> tier='profile', kind='rule', pinned=True\n"
            "   - Project-specific rule or decision -> tier='long', kind='rule' (or 'decision'), project='<repo-name>'\n"
            "3. CONFLICTING / REVOKED RULES: Whenever the user reverses, revokes, or changes an earlier rule or guardrail:\n"
            "   - Pass `supersedes='<old-path-or-id>'` to memory_save / memory_record_friction, OR call "
            "memory_forget(path, reason=...) to archive the obsolete note (pass purge=True only if explicitly asked "
            "to delete permanently).\n"
            "   - Always inspect `possible_conflicts` returned by memory_save / memory_record_friction and revoke any "
            "genuinely superseded rule.\n"
            "4. GOTCHA / BUG FIX SAVE: When you solve a non-obvious bug or uncover an environment quirk, call "
            "memory_save(tier='short', kind='gotcha', project='<repo-name>').\n"
            "5. RECALL: Call memory_briefing(project) at session start (if not already injected) and "
            "memory_search(query, project) before assuming project context or debugging a recurring issue.\n"
            "6. CONTINUITY & HANDOFF: After completing a meaningful feature/fix or pausing unfinished work, "
            "call memory_handoff(project, action='write', summary=..., next_steps=..., from_agent=...) so any "
            "other agent can immediately resume with full context.\n"
            "Always persist durable rules in my-memory rather than agent-isolated local memory."
        ),
    )

    def _vault() -> Path:
        return _ensure_vault(resolve_vault_dir(vault_override))

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def memory_briefing(
        project: str | None = None,
        max_chars: int = DEFAULT_BRIEFING_MAX_CHARS,
    ) -> str:
        """Return a lightweight (~2.5k chars) session-start briefing: global profile/ + open handoff + project index."""
        return build_briefing(_vault(), project=project, max_chars=max_chars)

    # Reinforces matched notes' hits and expires_at in Markdown + SQLite
    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_search(
        query: str,
        project: str | None = None,
        include_archive: bool = False,
        limit: int = 5,
    ) -> str:
        """Search notes via SQLite FTS5 (BM25) and automatically reinforce hits and TTL (+7d) on matched notes."""
        hits = search_notes(
            _vault(),
            query,
            project=project,
            include_archive=include_archive,
            limit=limit,
            reinforce=True,
        )
        return json.dumps([asdict(h) for h in hits], ensure_ascii=False, indent=2)

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_save(
        title: str,
        body: str,
        project: str | None = None,
        tier: str = "short",
        kind: str = "note",
        tags: list[str] | None = None,
        ttl_days: int = DEFAULT_TTL_DAYS,
        pinned: bool = False,
        supersedes: str | None = None,
    ) -> str:
        """Save a Markdown note and index it in FTS5. Pass `supersedes` (vault path or note id) to archive an obsolete conflicting rule atomically. Returns the note plus advisory `possible_conflicts`."""
        vault_dir = _vault()
        note, sup_res, conflicts = save_note_with_lifecycle(
            vault_dir,
            title=title,
            body=body,
            project=project,
            tier=tier,
            kind=kind,
            tags=tags or [],
            ttl_days=ttl_days,
            pinned=pinned,
            supersedes=supersedes,
        )
        payload = asdict(note)
        payload["possible_conflicts"] = [asdict(c) for c in conflicts]
        if sup_res is not None:
            payload["superseded_note"] = asdict(sup_res)
        return json.dumps(payload, ensure_ascii=False, indent=2)

    # Reinforces read note's hits and expires_at in Markdown + SQLite
    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_read(path: str) -> str:
        """Read a full note by its vault-relative path and reinforce its hit count and TTL."""
        vault_dir = _vault()
        note = read_note(vault_dir, path, reinforce=True)
        upsert_note(vault_dir, note)
        return json.dumps(asdict(note), ensure_ascii=False, indent=2)

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_handoff(
        project: str,
        action: str = "read",
        summary: str = "",
        next_steps: str = "",
        from_agent: str = "",
    ) -> str:
        """Read, write, or claim a project's handoff.md for cross-agent session continuity."""
        vault_dir = _vault()
        act = action.strip().lower()
        if act == "read":
            res = read_handoff(vault_dir, project)
        elif act == "write":
            res = write_handoff(
                vault_dir,
                project,
                summary=summary,
                next_steps=next_steps,
                from_agent=from_agent or "agent",
            )
        elif act == "claim":
            res = claim_handoff(
                vault_dir,
                project,
                claimed_by=from_agent or "agent",
            )
        else:
            raise ValueError(f"Invalid action for memory_handoff: '{action}'. Expected read, write, or claim.")
        return json.dumps(asdict(res), ensure_ascii=False, indent=2)

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def memory_consolidate(
        project: str | None = None,
        dry_run: bool = False,
    ) -> str:
        """Promote hot short/ notes to long/ or profile/, archive expired notes, regenerate index.md, and git commit."""
        res = consolidate_vault(_vault(), project=project, dry_run=dry_run)
        return json.dumps(asdict(res), ensure_ascii=False, indent=2)

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_record_friction(
        title: str,
        category: str,
        what_happened: str,
        root_cause: str,
        prevention: str,
        scope: str = "auto",
        project: str | None = None,
        stack: list[str] | None = None,
        tags: list[str] | None = None,
        supersedes: str | None = None,
    ) -> str:
        f"""Record a structured user frustration in concise English to prevent recurrence. Valid categories: {', '.join(FRICTION_CATEGORIES)}. Automatically routes by category (autonomy/communication/tooling -> global profile; tech -> stack-scoped; others -> project), detects recurrence without reinforcing opposite-polarity rules, and returns advisory `possible_conflicts`."""
        res = record_friction(
            _vault(),
            title=title,
            category=category,
            what_happened=what_happened,
            root_cause=root_cause,
            prevention=prevention,
            scope=scope,
            project=project,
            stack=stack,
            tags=tags,
            supersedes=supersedes,
        )
        return json.dumps(asdict(res), ensure_ascii=False, indent=2)

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=False,
        )
    )
    def memory_forget(
        path: str,
        reason: str = "",
        purge: bool = False,
    ) -> str:
        """Revoke and archive an obsolete note or guardrail by vault-relative path or note id (removes it from briefing and default search). Pass purge=True only when explicitly asked to delete the Markdown file permanently."""
        res = forget_note(
            _vault(),
            path,
            reason=reason,
            purge=purge,
        )
        return json.dumps(asdict(res), ensure_ascii=False, indent=2)

    return mcp


def run_stdio_server(vault_override: str | Path | None = None) -> None:
    """Run the MCP server over stdio transport (no background HTTP daemon)."""
    server = build_mcp_server(vault_override=vault_override)
    server.run(transport="stdio")
