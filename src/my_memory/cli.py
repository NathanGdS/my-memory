"""Command-line interface for my-memory."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from my_memory import __version__
from my_memory.agents import SUPPORTED_AGENTS, setup_agents
from my_memory.bootstrap import DEFAULT_BOOTSTRAP_DAYS, BootstrapResult, bootstrap_vault
from my_memory.briefing import DEFAULT_BRIEFING_MAX_CHARS, build_briefing
from my_memory.config import (
    DEFAULT_TTL_DAYS,
    FRICTION_CATEGORIES,
    VALID_FRICTION_SCOPES,
    VALID_KINDS,
    VALID_TIERS,
    resolve_vault_dir,
)
from my_memory.consolidate import consolidate_vault
from my_memory.dashboard import (
    create_dashboard_server,
    open_in_browser,
    perform_dashboard_sync,
    write_dashboard_html,
)
from my_memory.frictions import list_frictions, record_friction
from my_memory.handoff import claim_handoff, read_handoff, write_handoff
from my_memory.hooks import format_session_start_output, parse_hook_stdin, run_session_end_hook
from my_memory.how_it_works import (
    build_how_it_works_data,
    render_how_it_works_text,
    write_how_it_works_html,
)
from my_memory.index import reindex_vault, search_notes, upsert_note
from my_memory.lifecycle import forget_note, save_note_with_lifecycle
from my_memory.models import parse_ttl_days
from my_memory.profile_sync import apply_profile_to_file
from my_memory.sync import sync_vault
from my_memory.vault import init_vault, read_note


def _print_bootstrap_summary(res: BootstrapResult) -> None:
    prefix = "[DRY-RUN] " if res.dry_run else ""
    agents_str = ", ".join(res.detected_agents) if res.detected_agents else "none"
    print(f"{prefix}Bootstrap summary (detected agents: {agents_str}):")
    print(f"  - Global profile notes (profile/):     {len(res.imported_profile)}")
    for item in res.imported_profile:
        print(f"      * [{item.source_agent}] {item.title} -> {item.path}")
    print(f"  - Curated memories (long/):            {len(res.imported_long)}")
    for item in res.imported_long:
        print(f"      * [{item.source_agent}] {item.title} -> {item.path}")
    print(f"  - Recent project digests (short/):     {len(res.imported_short)}")
    for item in res.imported_short:
        print(f"      * [{item.source_agent}] {item.title} -> {item.path}")
    if res.skipped_existing:
        print(f"  - Skipped already-imported items:      {res.skipped_existing}")
    if not res.dry_run:
        print(f"  - Consolidated index.md & FTS5 ({res.indexed_notes} total notes indexed).")


def _cmd_init(args: argparse.Namespace, vault_dir: Path) -> int:
    result = init_vault(vault_dir, git_init=not args.no_git)
    indexed = reindex_vault(vault_dir)
    result["indexed_notes"] = indexed

    boot_res: BootstrapResult | None = None
    if args.bootstrap:
        boot_res = bootstrap_vault(
            vault_dir,
            days=args.days,
            auto_commit=not args.no_git,
        )
        result["bootstrap"] = asdict(boot_res)
        result["indexed_notes"] = boot_res.indexed_notes

    agent_results = []
    if args.setup_agents:
        agent_results = [
            asdict(r)
            for r in setup_agents(
                vault_dir=vault_dir,
                agents=args.agents or None,
                install_hooks=not args.no_hooks,
                sync_rules=not args.no_rules,
            )
        ]
        result["agents"] = agent_results

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"Vault ready at: {result['vault_dir']}")
    created = result["created"]
    if created:
        print(f"Created ({len(created)}): {', '.join(created)}")
    else:
        print("Vault structure already exists (no files overwritten).")
    if result["git_initialized"]:
        print("Initialized Git repository in vault.")
    print(f"Updated SQLite FTS5 index ({result['indexed_notes']} notes).")

    if args.setup_agents:
        print("\nAgent MCP, hooks & trigger configuration:")
        for ar in agent_results:
            extras = []
            if ar.get("hooks_path"):
                extras.append(f"hooks={ar['hooks_path']}")
            if ar.get("rules_path"):
                extras.append(f"rules={ar['rules_path']}")
            extra_str = f" [{', '.join(extras)}]" if extras else ""
            print(f"  - {ar['agent']}: {ar['status']} ({ar['config_path']}){extra_str}")

    if boot_res is not None:
        print()
        _print_bootstrap_summary(boot_res)
    return 0


def _cmd_add(args: argparse.Namespace, vault_dir: Path) -> int:
    if not vault_dir.exists():
        init_vault(vault_dir)

    body = args.body
    if body == "-":
        body = sys.stdin.read()
    elif body is None:
        body = ""

    tags: list[str] = []
    if args.tags:
        for item in args.tags:
            tags.extend(t.strip() for t in item.split(",") if t.strip())

    ttl_days = parse_ttl_days(args.ttl, default=DEFAULT_TTL_DAYS)
    note, sup_res, conflicts = save_note_with_lifecycle(
        vault_dir,
        title=args.title,
        body=body,
        project=args.project,
        tier=args.tier,
        kind=args.kind,
        tags=tags,
        ttl_days=ttl_days,
        pinned=args.pinned,
        supersedes=args.supersedes,
    )

    if args.json:
        payload = asdict(note)
        payload["possible_conflicts"] = [asdict(c) for c in conflicts]
        if sup_res is not None:
            payload["superseded_note"] = asdict(sup_res)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    ttl_info = f"expires={note.expires_at}" if note.expires_at else "no expiration"
    print(f"Saved note: {note.path} ({note.tier}/{note.kind}, {ttl_info})")
    if sup_res is not None:
        print(f"Superseded: {sup_res.old_path} -> {sup_res.new_path}")
    if conflicts:
        print("Possible conflicts detected:")
        for c in conflicts:
            flag = " [OPPOSITE POLARITY]" if c.opposite_polarity else ""
            print(f"  - {c.path} ({c.tier}/{c.kind}){flag}: {c.excerpt}")
    return 0


def _cmd_forget(args: argparse.Namespace, vault_dir: Path) -> int:
    res = forget_note(
        vault_dir,
        args.target,
        reason=args.reason,
        purge=args.purge,
    )
    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0
    if res.purged:
        print(f"Purged note permanently: {res.old_path}")
    else:
        print(f"Archived ({res.status}): {res.old_path} -> {res.new_path}")
    return 0


def _cmd_search(args: argparse.Namespace, vault_dir: Path) -> int:
    hits = search_notes(
        vault_dir,
        args.query,
        project=args.project,
        tier=args.tier,
        include_archive=args.include_archive,
        limit=args.limit,
        reinforce=not args.no_reinforce,
    )

    if args.json:
        print(json.dumps([asdict(h) for h in hits], ensure_ascii=False, indent=2))
        return 0

    if not hits:
        print("No matching notes found.")
        return 0

    for i, hit in enumerate(hits, start=1):
        meta = f"[{hit.tier}/{hit.kind}]"
        if hit.project:
            meta += f" proj={hit.project}"
        meta += f" hits={hit.hits}"
        if hit.expires_at:
            meta += f" exp={hit.expires_at}"
        print(f"{i}. {hit.title}  {meta}")
        print(f"   path: {hit.path}")
        if hit.snippet:
            clean_snip = " ".join(hit.snippet.splitlines())
            print(f"   > {clean_snip}")
    return 0


def _cmd_read(args: argparse.Namespace, vault_dir: Path) -> int:
    note = read_note(vault_dir, args.path, reinforce=not args.no_reinforce)
    if not args.no_reinforce:
        upsert_note(vault_dir, note)

    if args.json:
        print(json.dumps(asdict(note), ensure_ascii=False, indent=2))
        return 0

    if args.raw:
        print(note.to_markdown(), end="")
        return 0

    meta_parts = [f"path={note.path}", f"tier={note.tier}", f"kind={note.kind}", f"hits={note.hits}"]
    if note.project:
        meta_parts.append(f"project={note.project}")
    if note.expires_at:
        meta_parts.append(f"expires_at={note.expires_at}")
    if note.tags:
        meta_parts.append(f"tags={','.join(note.tags)}")
    print(" | ".join(meta_parts))
    print("-" * 60)
    print(note.body)
    return 0


def _cmd_briefing(args: argparse.Namespace, vault_dir: Path) -> int:
    text = build_briefing(vault_dir, project=args.project, max_chars=args.max_chars)
    if args.json:
        print(json.dumps({"project": args.project, "briefing": text}, ensure_ascii=False, indent=2))
        return 0
    print(text, end="")
    return 0


def _cmd_handoff(args: argparse.Namespace, vault_dir: Path) -> int:
    if not vault_dir.exists():
        init_vault(vault_dir)

    action = args.action.strip().lower()
    if action == "read":
        res = read_handoff(vault_dir, args.project)
    elif action == "write":
        res = write_handoff(
            vault_dir,
            args.project,
            summary=args.summary,
            next_steps=args.next_steps,
            from_agent=args.from_agent or "agent",
        )
    elif action == "claim":
        res = claim_handoff(
            vault_dir,
            args.project,
            claimed_by=args.from_agent or "agent",
        )
    else:
        raise ValueError(f"Invalid action: {action}")

    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0

    if not res.exists:
        print(f"No handoff found for project '{res.project}'.")
        return 0

    print(f"Handoff [{res.project}] status={res.status} from={res.from_agent} updated={res.updated_at}")
    if res.claimed_by:
        print(f"Claimed by: {res.claimed_by}")
    if res.summary:
        print(f"\nSummary:\n{res.summary}")
    if res.next_steps:
        print(f"\nNext Steps:\n{res.next_steps}")
    return 0


def _cmd_bootstrap(args: argparse.Namespace, vault_dir: Path) -> int:
    res = bootstrap_vault(
        vault_dir,
        days=args.days,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
        auto_commit=not args.no_commit,
    )
    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0
    _print_bootstrap_summary(res)
    return 0


def _cmd_consolidate(args: argparse.Namespace, vault_dir: Path) -> int:
    res = consolidate_vault(
        vault_dir,
        project=args.project,
        dry_run=args.dry_run,
        auto_commit=not args.no_commit,
    )

    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0

    prefix = "[DRY-RUN] " if res.dry_run else ""
    print(f"{prefix}Consolidation complete:")
    print(f"  - Promoted to long/:    {len(res.promoted_to_long)}")
    for m in res.promoted_to_long:
        print(f"      * {m.title}: {m.old_path} -> {m.new_path} ({m.reason})")
    print(f"  - Promoted to profile/: {len(res.promoted_to_profile)}")
    for m in res.promoted_to_profile:
        print(f"      * {m.title}: {m.old_path} -> {m.new_path} ({m.reason})")
    print(f"  - Archived (archive/):  {len(res.archived)}")
    for m in res.archived:
        print(f"      * {m.title}: {m.old_path} -> {m.new_path} ({m.reason})")
    if not res.dry_run:
        print(f"  - Updated index.md, {res.indexed_notes} notes indexed.")
        if res.committed:
            print(f"  - Git commit: {res.commit_message}")
    return 0


def _cmd_profile_apply(args: argparse.Namespace, vault_dir: Path) -> int:
    targets: list[Path] = []
    if args.target:
        targets.append(Path(args.target))
    elif args.all_agents:
        home = Path.home()
        targets.append(home / ".claude" / "CLAUDE.md")
        if (home / ".codex").exists():
            targets.append(home / ".codex" / "AGENTS.md")
    else:
        targets.append(Path.home() / ".claude" / "CLAUDE.md")

    results = [apply_profile_to_file(vault_dir, t) for t in targets]
    if args.json:
        payload = results[0] if len(results) == 1 and not args.all_agents else results
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    for r in results:
        print(f"Applied profile ({r['action']}): {r['target']}")
    return 0


def _cmd_hook(args: argparse.Namespace, vault_dir: Path) -> int:
    payload = parse_hook_stdin()
    if args.event == "session-start":
        out = format_session_start_output(
            vault_dir,
            agent=args.agent,
            payload=payload,
            explicit_project=args.project,
        )
        print(out)
        return 0
    if args.event == "session-end":
        out = run_session_end_hook(
            vault_dir,
            agent=args.agent,
            payload=payload,
            explicit_project=args.project,
            force=args.force,
        )
        print(out)
        return 0
    raise ValueError(f"Unknown hook event: {args.event}")


def _cmd_reindex(args: argparse.Namespace, vault_dir: Path) -> int:
    count = reindex_vault(vault_dir)
    if args.json:
        print(json.dumps({"vault_dir": str(vault_dir), "indexed_notes": count}, ensure_ascii=False))
        return 0
    print(f"Reindex complete: {count} notes indexed in {vault_dir / '.index' / 'memory.sqlite'}")
    return 0


def _cmd_sync(args: argparse.Namespace, vault_dir: Path) -> int:
    res = sync_vault(vault_dir, remote=args.remote, auto_commit=not args.no_commit)
    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0
    print(res.message)
    return 0


def _cmd_dashboard(args: argparse.Namespace, vault_dir: Path) -> int:
    if args.sync_first:
        perform_dashboard_sync(vault_dir)

    out_override = Path(args.output) if args.output else None
    html_path = write_dashboard_html(vault_dir, output_path=out_override)

    if args.static:
        if not args.no_open:
            open_in_browser(html_path.as_uri())
        if args.json:
            print(json.dumps({"mode": "static", "html_path": str(html_path)}, ensure_ascii=False, indent=2))
            return 0
        print(f"Dashboard HTML written to: {html_path}")
        return 0

    server, base_url, _ = create_dashboard_server(vault_dir, host="127.0.0.1", port=args.port)
    try:
        if args.json:
            print(json.dumps({"mode": "live", "url": base_url, "html_path": str(html_path)}, ensure_ascii=False))
            sys.stdout.flush()
        else:
            print(f"Live Telemetry Dashboard running at: {base_url}")
            print(f"Static snapshot saved at: {html_path}")
            print("Click 'Sync Now' in the top bar anytime, or press Ctrl+C here to stop.")
        if not args.no_open:
            open_in_browser(base_url)
        server.serve_forever()
    except KeyboardInterrupt:
        if not args.json:
            print("\nDashboard server stopped.")
    finally:
        server.server_close()
    return 0


def _cmd_how_it_works(args: argparse.Namespace, vault_dir: Path) -> int:
    if args.text:
        if args.json:
            print(
                json.dumps(
                    {"mode": "text", "guide": build_how_it_works_data()},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        print(render_how_it_works_text())
        return 0

    out_override = Path(args.output) if args.output else None
    html_path = write_how_it_works_html(vault_dir, output_path=out_override)
    if not args.no_open:
        open_in_browser(html_path.as_uri())

    if args.json:
        print(
            json.dumps(
                {
                    "mode": "html",
                    "html_path": str(html_path),
                    "guide": build_how_it_works_data(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"How It Works guide written to: {html_path}")
    print("Tip: pass --text to print the ASCII guide directly in your terminal.")
    return 0


def _cmd_friction_add(args: argparse.Namespace, vault_dir: Path) -> int:
    tags: list[str] = []
    if args.tags:
        for item in args.tags:
            tags.extend(t.strip() for t in item.split(",") if t.strip())
    stack: list[str] = []
    if args.stack:
        for item in args.stack:
            stack.extend(s.strip() for s in item.split(",") if s.strip())

    res = record_friction(
        vault_dir,
        title=args.title,
        category=args.category,
        what_happened=args.what,
        root_cause=args.cause,
        prevention=args.prevention,
        scope=args.scope,
        project=args.project,
        stack=stack,
        tags=tags,
        supersedes=args.supersedes,
    )
    if args.json:
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0
    print(f"{res.notice} ({res.path})")
    return 0


def _cmd_friction_list(args: argparse.Namespace, vault_dir: Path) -> int:
    notes = list_frictions(
        vault_dir,
        category=args.category,
        project=args.project,
        tier=args.tier,
        include_archive=args.include_archive,
    )
    if args.json:
        payload = [
            {
                "path": n.path,
                "title": n.title,
                "tier": n.tier,
                "category": n.category,
                "recurrence": n.recurrence,
                "prevention": n.prevention,
                "project": n.project,
                "stack": n.stack,
                "seen_in_projects": n.seen_in_projects,
                "pinned": n.pinned,
                "last_accessed": n.last_accessed,
            }
            for n in notes
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not notes:
        print("No frictions recorded.")
        return 0
    for n in notes:
        cat = n.category or "other"
        scope_label = f"tech/{n.stack[0]}" if (n.tier == "tech" and n.stack) else (n.project or "global")
        print(f"- [{cat}] (x{n.recurrence}, {scope_label}) {n.prevention or n.title} [{n.path}]")
    return 0


def _cmd_mcp(args: argparse.Namespace, vault_dir: Path) -> int:
    from my_memory.mcp_server import run_stdio_server

    run_stdio_server(vault_override=args.vault)
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--vault",
        default=None,
        help="Vault directory path (default: $MY_MEMORY_DIR or ~/my-memory)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output",
    )

    parser = argparse.ArgumentParser(
        prog="my-memory",
        description="Lightweight local memory for AI coding agents backed by Markdown, Git, and SQLite FTS5.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", parents=[common], help="Initialize the local memory vault")
    p_init.add_argument("--no-git", action="store_true", help="Do not initialize a Git repository inside the vault")
    p_init.add_argument(
        "--setup-agents",
        action="store_true",
        help="Register `my-memory mcp` across detected AI coding agents",
    )
    p_init.add_argument(
        "--agents",
        action="append",
        default=[],
        help=f"Explicit agents to configure ({', '.join(SUPPORTED_AGENTS)}, all)",
    )
    p_init.add_argument(
        "--bootstrap",
        action="store_true",
        help="Import global rules, curated memories, and recent sessions from installed agents",
    )
    p_init.add_argument(
        "--no-hooks",
        action="store_true",
        help="Skip installing SessionStart and SessionEnd/Stop lifecycle hooks during --setup-agents",
    )
    p_init.add_argument(
        "--no-rules",
        action="store_true",
        help="Skip syncing global trigger rules into ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md",
    )
    p_init.add_argument(
        "--days",
        type=int,
        default=DEFAULT_BOOTSTRAP_DAYS,
        help=f"Lookback window in days when --bootstrap is used (default: {DEFAULT_BOOTSTRAP_DAYS})",
    )
    p_init.set_defaults(func=_cmd_init)

    # bootstrap
    p_boot = sub.add_parser(
        "bootstrap",
        parents=[common],
        help="Populate the vault from installed agents (rules, curated memories, and recent sessions)",
    )
    p_boot.add_argument(
        "--days",
        type=int,
        default=DEFAULT_BOOTSTRAP_DAYS,
        help=f"Lookback window in days for recent sessions (default: {DEFAULT_BOOTSTRAP_DAYS})",
    )
    p_boot.add_argument("--dry-run", action="store_true", help="Preview what would be imported without writing files")
    p_boot.add_argument("--overwrite", action="store_true", help="Re-import and overwrite previously bootstrapped notes")
    p_boot.add_argument("--no-commit", action="store_true", help="Skip automatic Git commit in the vault")
    p_boot.set_defaults(func=_cmd_bootstrap)

    # add
    p_add = sub.add_parser("add", parents=[common], help="Save a new Markdown note to the vault")
    p_add.add_argument("title", help="Note title")
    p_add.add_argument("--body", default="", help="Markdown body (pass '-' to read from stdin)")
    p_add.add_argument("--project", default=None, help="Project name (ignored when tier=profile)")
    p_add.add_argument("--tier", default="short", choices=VALID_TIERS, help="Memory tier")
    p_add.add_argument("--kind", default="note", choices=VALID_KINDS, help="Note kind")
    p_add.add_argument("--tags", action="append", default=[], help="Comma-separated tags")
    p_add.add_argument("--ttl", default=f"{DEFAULT_TTL_DAYS}d", help="TTL for short-term notes (e.g. 7d, 14d)")
    p_add.add_argument("--pinned", action="store_true", help="Pin note (immune to TTL expiration)")
    p_add.add_argument(
        "--supersedes",
        default=None,
        help="Vault-relative path or ID of an older note to archive as superseded",
    )
    p_add.set_defaults(func=_cmd_add)

    # forget
    p_forget = sub.add_parser(
        "forget",
        parents=[common],
        help="Revoke and archive an obsolete note or guardrail (or permanently delete with --purge)",
    )
    p_forget.add_argument("target", help="Vault-relative path or note ID to revoke/archive")
    p_forget.add_argument("--reason", default="", help="Optional reason for revoking this note")
    p_forget.add_argument(
        "--purge",
        action="store_true",
        help="Permanently delete the Markdown file from disk instead of moving it to archive/",
    )
    p_forget.set_defaults(func=_cmd_forget)

    # search
    p_search = sub.add_parser("search", parents=[common], help="Search notes via SQLite FTS5 (BM25)")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--project", default=None, help="Filter by project (always includes global profile/)")
    p_search.add_argument("--tier", default=None, choices=VALID_TIERS, help="Filter by memory tier")
    p_search.add_argument("--include-archive", action="store_true", help="Include archived notes")
    p_search.add_argument("--limit", type=int, default=5, help="Maximum results to return (default: 5)")
    p_search.add_argument(
        "--no-reinforce",
        action="store_true",
        help="Do not increment hit count or extend expires_at",
    )
    p_search.set_defaults(func=_cmd_search)

    # read
    p_read = sub.add_parser("read", parents=[common], help="Read a full note by its vault-relative path")
    p_read.add_argument("path", help="Vault-relative path to the Markdown note")
    p_read.add_argument("--no-reinforce", action="store_true", help="Do not increment hit count or extend TTL")
    p_read.add_argument("--raw", action="store_true", help="Print raw Markdown including YAML frontmatter")
    p_read.set_defaults(func=_cmd_read)

    # briefing
    p_brief = sub.add_parser("briefing", parents=[common], help="Generate a compact session-start briefing")
    p_brief.add_argument("--project", default=None, help="Project name")
    p_brief.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_BRIEFING_MAX_CHARS,
        help=f"Maximum character budget (default: {DEFAULT_BRIEFING_MAX_CHARS})",
    )
    p_brief.set_defaults(func=_cmd_briefing)

    # handoff
    p_handoff = sub.add_parser("handoff", parents=[common], help="Read, write, or claim a project's handoff.md")
    p_handoff.add_argument("project", help="Project name")
    p_handoff.add_argument("--action", default="read", choices=("read", "write", "claim"), help="Handoff action")
    p_handoff.add_argument("--summary", default="", help="Session summary (for action=write)")
    p_handoff.add_argument("--next-steps", default="", help="Next steps (for action=write)")
    p_handoff.add_argument("--from-agent", default="agent", help="Agent identifier (e.g. claude, antigravity, codex)")
    p_handoff.set_defaults(func=_cmd_handoff)

    # consolidate
    p_cons = sub.add_parser(
        "consolidate",
        parents=[common],
        help="Promote hot short/ notes, archive expired notes, and refresh index.md",
    )
    p_cons.add_argument("--project", default=None, help="Restrict consolidation to a single project")
    p_cons.add_argument("--dry-run", action="store_true", help="Preview promotions and archivals without modifying files")
    p_cons.add_argument("--no-commit", action="store_true", help="Skip automatic Git commit in the vault")
    p_cons.set_defaults(func=_cmd_consolidate)

    # profile
    p_profile = sub.add_parser("profile", help="Manage global profile synchronization")
    profile_sub = p_profile.add_subparsers(dest="profile_command", required=True)
    p_prof_apply = profile_sub.add_parser(
        "apply",
        parents=[common],
        help="Sync global profile/ block into agent instruction files (default: ~/.claude/CLAUDE.md)",
    )
    p_prof_apply.add_argument("--target", default=None, help="Target instruction file (default: ~/.claude/CLAUDE.md)")
    p_prof_apply.add_argument(
        "--all-agents",
        action="store_true",
        help="Sync into both ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md (when Codex is installed)",
    )
    p_prof_apply.set_defaults(func=_cmd_profile_apply)

    # hook
    p_hook = sub.add_parser("hook", parents=[common], help="Execute an agent lifecycle hook handler")
    p_hook.add_argument("event", choices=("session-start", "session-end"), help="Lifecycle hook event")
    p_hook.add_argument("--agent", default="claude", choices=SUPPORTED_AGENTS, help="Calling agent format")
    p_hook.add_argument("--project", default=None, help="Explicit project override")
    p_hook.add_argument("--force", action="store_true", help="Bypass consolidation debounce on session-end")
    p_hook.set_defaults(func=_cmd_hook)

    # reindex
    p_reindex = sub.add_parser("reindex", parents=[common], help="Rebuild the SQLite FTS5 index from Markdown files")
    p_reindex.set_defaults(func=_cmd_reindex)

    # sync
    p_sync = sub.add_parser("sync", parents=[common], help="Sync the vault via Git (pull --rebase + reindex + push)")
    p_sync.add_argument("--remote", default="origin", help="Git remote name (default: origin)")
    p_sync.add_argument("--no-commit", action="store_true", help="Do not auto-commit local changes before pulling")
    p_sync.set_defaults(func=_cmd_sync)

    # dashboard
    p_dash = sub.add_parser(
        "dashboard",
        parents=[common],
        help="Open the interactive HTML telemetry dashboard with 1-click Sync Now",
    )
    p_dash.add_argument(
        "--static",
        action="store_true",
        help="Write standalone HTML file and exit immediately without starting the local sync server",
    )
    p_dash.add_argument("--output", default=None, help="Output path for the HTML file (default: <vault>/.index/dashboard.html)")
    p_dash.add_argument("--port", type=int, default=0, help="Local 127.0.0.1 port (default: 0 = automatic free port)")
    p_dash.add_argument("--no-open", action="store_true", help="Do not open the dashboard in a browser tab")
    p_dash.add_argument("--sync-first", action="store_true", help="Run a sync/consolidate pass before opening")
    p_dash.set_defaults(func=_cmd_dashboard)

    # how-it-works
    p_hiw = sub.add_parser(
        "how-it-works",
        parents=[common],
        help="Open the interactive visual How It Works guide in your browser (or print with --text)",
    )
    p_hiw.add_argument(
        "--text",
        action="store_true",
        help="Print the ASCII architecture and lifecycle walkthrough in the terminal instead of opening HTML",
    )
    p_hiw.add_argument(
        "--output",
        default=None,
        help="Output path for the HTML guide (default: <vault>/.index/how-it-works.html)",
    )
    p_hiw.add_argument("--no-open", action="store_true", help="Write the HTML guide without opening a browser tab")
    p_hiw.set_defaults(func=_cmd_how_it_works)

    # friction
    p_fric = sub.add_parser("friction", help="Record and inspect structured user frustrations and guardrails")
    fric_sub = p_fric.add_subparsers(dest="friction_command", required=True)

    p_f_add = fric_sub.add_parser("add", parents=[common], help="Record or reinforce a structured frustration")
    p_f_add.add_argument("title", help="Short English title for the frustration")
    p_f_add.add_argument("--category", required=True, choices=FRICTION_CATEGORIES, help="Frustration origin category")
    p_f_add.add_argument("--what", required=True, help="What happened that caused frustration")
    p_f_add.add_argument("--cause", required=True, help="Root cause diagnosis")
    p_f_add.add_argument("--prevention", required=True, help="Actionable prevention rule for future sessions")
    p_f_add.add_argument("--scope", default="auto", choices=VALID_FRICTION_SCOPES, help="Routing scope (default: auto)")
    p_f_add.add_argument("--project", default=None, help="Active project name")
    p_f_add.add_argument("--stack", action="append", default=[], help="Comma-separated tech stack tokens")
    p_f_add.add_argument("--tags", action="append", default=[], help="Comma-separated extra tags")
    p_f_add.add_argument(
        "--supersedes",
        default=None,
        help="Vault-relative path or ID of an older rule/friction to archive as superseded",
    )
    p_f_add.set_defaults(func=_cmd_friction_add)

    p_f_list = fric_sub.add_parser("list", parents=[common], help="List recorded frustrations sorted by recurrence")
    p_f_list.add_argument("--category", default=None, choices=FRICTION_CATEGORIES, help="Filter by category")
    p_f_list.add_argument("--project", default=None, help="Filter by project")
    p_f_list.add_argument("--tier", default=None, choices=VALID_TIERS, help="Filter by tier")
    p_f_list.add_argument("--include-archive", action="store_true", help="Include archived frictions")
    p_f_list.set_defaults(func=_cmd_friction_list)

    # mcp
    p_mcp = sub.add_parser("mcp", parents=[common], help="Start the stdio MCP server")
    p_mcp.set_defaults(func=_cmd_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    # Ensure piped stdout/stderr (used by agent hooks on Windows) always emit clean UTF-8 without cp1252 errors
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8")
            except Exception:
                pass

    parser = build_parser()
    args = parser.parse_args(argv)
    vault_dir = resolve_vault_dir(getattr(args, "vault", None))
    try:
        return int(args.func(args, vault_dir))
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
