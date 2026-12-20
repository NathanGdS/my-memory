"""Interactive HTML and terminal 'How It Works' guide for my-memory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from my_memory import __version__
from my_memory.config import (
    DEFAULT_TTL_DAYS,
    FRICTION_CATEGORIES,
    FRICTION_PROMOTE_PROJECTS_THRESHOLD,
    GLOBAL_DEFAULT_FRICTION_CATEGORIES,
    INDEX_DIR_NAME,
    PROMOTE_HITS_THRESHOLD,
    REINFORCE_EXTEND_DAYS,
    SQLITE_BUSY_TIMEOUT_MS,
)

_FRICTION_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "autonomy": (
        "Acting without asking (paid APIs/models, auto-commit, launching external apps)",
        "User: 'Never spend paid API credits without asking me first.'",
    ),
    "communication": (
        "Response style, tone, verbosity, formatting, or language habits",
        "User: 'Keep summaries short and direct — skip boilerplate.'",
    ),
    "tooling": (
        "Local tools, OS quirks, browsers, Docker, or CLI path habits",
        "User: 'Open HTML previews directly in Chrome, not headless tools.'",
    ),
    "tech": (
        "Language, framework, game engine, or library-specific pitfalls",
        "User: 'In FastAPI with allow_credentials=True, never use allow_origins=[\"*\"]'",
    ),
    "planning": (
        "Scoping, skipping design steps, scope creep, or unverified assumptions",
        "User: 'Confirm the plan before refactoring multiple modules.'",
    ),
    "execution": (
        "Omissions, skipping tests/verification, regressions, or incomplete edits",
        "User: 'Always run pytest before claiming a fix is complete.'",
    ),
    "workflow": (
        "Git conventions, commit trailers, PR sizing, or spec/ADR locations",
        "User: 'Never add Co-Authored-By trailers to git commits in this repo.'",
    ),
    "design": (
        "Visual taste, dark/light theme, color palette, typography, and UI polish",
        "User: 'Prefer dark theme with rounded cards and avoid green accents.'",
    ),
    "other": (
        "Any recurring frustration that does not fit the specific buckets above",
        "User: 'Do not overwrite local scratch fixtures during test runs.'",
    ),
}


def build_how_it_works_data() -> dict[str, Any]:
    """Build the structured single-source-of-truth guide payload for HTML, text, and JSON."""
    friction_routing: list[dict[str, Any]] = []
    for cat in FRICTION_CATEGORIES:
        covers, example = _FRICTION_DESCRIPTIONS[cat]
        if cat in GLOBAL_DEFAULT_FRICTION_CATEGORIES:
            scope = "global"
            destination = "profile/frictions/<slug>.md"
            injection = "Injected in every project's SessionStart ## Guardrails"
            accent = "violet"
        elif cat == "tech":
            scope = "tech"
            destination = "tech/<stack>/<slug>.md"
            injection = "Injected only when overview.md stack matches <stack>"
            accent = "cyan"
        else:
            scope = "project"
            destination = "projects/<project>/long/frictions/<slug>.md"
            injection = (
                f"Injected in <project>; auto-promotes to profile/frictions/ after "
                f"{FRICTION_PROMOTE_PROJECTS_THRESHOLD}+ projects"
            )
            accent = "rose"
        friction_routing.append(
            {
                "category": cat,
                "scope": scope,
                "destination": destination,
                "covers": covers,
                "example": example,
                "injection": injection,
                "accent": accent,
            }
        )

    stages: list[dict[str, Any]] = [
        {
            "id": "wake-up",
            "number": "01",
            "title": "Wake Up Briefing",
            "tagline": "Turn-1 context injected automatically — zero manual copy-paste",
            "accent": "cyan",
            "trigger": "SessionStart hook (Claude Code, Codex, Antigravity)",
            "summary": (
                "The moment a coding session starts, my-memory detects your active repo "
                "(even inside .claude/worktrees/), generates or refreshes overview.md, and "
                "injects a compact token-budgeted briefing before your first prompt."
            ),
            "what_happens": [
                "Detects active project root & git worktree parent automatically",
                "Injects priority ## Guardrails (global + stack-matched tech/ + project)",
                "Loads open handoff.md, recent Git activity, global profile/, and note map",
                "Runs in milliseconds offline — zero LLM calls, zero background daemons",
            ],
            "files_touched": [
                "projects/<project>/long/overview.md",
                "projects/<project>/handoff.md",
                "profile/ + tech/<stack>/",
            ],
            "snippet_label": "Automatic SessionStart Hook Output",
            "snippet": (
                "# Memory Briefing (my-app)\n\n"
                "## Guardrails (Learned from Frustrations)\n"
                "- [global · x3] Never add Co-Authored-By trailers to commits\n"
                "- [tech:fastapi · x2] List explicit origins when allow_credentials=True\n\n"
                "## Project Overview (projects/my-app/long/overview.md)\n"
                "- Stack: Python 3.12, FastAPI, PostgreSQL, pytest\n"
                "## Active Handoff (from claude -> open)\n"
                "- Next: Add integration tests for token refresh"
            ),
        },
        {
            "id": "work-reinforce",
            "number": "02",
            "title": "Work & Reinforce",
            "tagline": "BM25 search strengthens what you actually use; noise fades naturally",
            "accent": "blue",
            "trigger": "MCP tools: memory_search, memory_read, memory_save",
            "summary": (
                "During your session, agents query the local SQLite FTS5 index with BM25 ranking "
                "and write new preferences or bug gotchas as plain Markdown notes with YAML frontmatter."
            ),
            "what_happens": [
                f"Every search hit or read increments hits += 1 and extends TTL by +{REINFORCE_EXTEND_DAYS}d",
                f"New short-term notes start with a {DEFAULT_TTL_DAYS}-day TTL so one-off chatter never bloats memory",
                "Standing rules ('always do X' / 'never do Y') save immediately to profile/ or long/",
                "Upserted straight into .index/memory.sqlite (WAL mode) for instant cross-agent visibility",
            ],
            "files_touched": [
                "projects/<project>/short/YYYY-MM-DD-<slug>.md",
                "profile/<slug>.md",
                ".index/memory.sqlite (FTS5 WAL)",
            ],
            "snippet_label": "Plain Markdown Note with YAML Frontmatter",
            "snippet": (
                "---\n"
                "id: 2026-12-20-fastapi-cors-gotcha\n"
                "tier: short\n"
                "kind: gotcha\n"
                "project: my-app\n"
                "tags: [fastapi, cors]\n"
                "expires_at: '2026-12-27'\n"
                "hits: 2   # +1 hit & +7d TTL on every search/read\n"
                "---\n\n"
                "# FastAPI CORS Error on Localhost\n\n"
                "With allow_credentials=True, list explicit origins instead of ['*']."
            ),
        },
        {
            "id": "frustration-learning",
            "number": "03",
            "title": "Frustration Learning",
            "tagline": "Every correction becomes a permanent, stack-aware guardrail",
            "accent": "rose",
            "trigger": "MCP tool: memory_record_friction (or CLI: my-memory friction add)",
            "summary": (
                "When an agent annoys you, skips tests, ignores visual taste, or repeats a mistake, "
                "my-memory fixes the issue first and records a structured diagnosis in concise English: "
                "what happened, root cause, and actionable prevention."
            ),
            "what_happens": [
                "Routes automatically across 9 categories to profile/frictions/, tech/<stack>/, or long/frictions/",
                "Similar frustrations reinforce the existing note (recurrence += 1, pinned = true) — no duplicates",
                f"If a project friction recurs across {FRICTION_PROMOTE_PROJECTS_THRESHOLD}+ repos, it auto-promotes to global profile/",
                "Surfaces at the top of future SessionStart briefings sorted by recurrence",
            ],
            "files_touched": [
                "profile/frictions/<slug>.md",
                "tech/<stack>/<slug>.md",
                "projects/<project>/long/frictions/<slug>.md",
            ],
            "snippet_label": "Structured Frustration Capture",
            "snippet": (
                "memory_record_friction(\n"
                "  title='Never add Co-Authored-By trailers to commits',\n"
                "  category='workflow',\n"
                "  what_happened='Agent appended a Co-Authored-By trailer to git commit.',\n"
                "  root_cause='Default commit template included a co-author trailer.',\n"
                "  prevention='Omit Co-Authored-By trailers from all commit messages.',\n"
                "  project='my-app'\n"
                ")\n"
                "# -> Guardrail saved & reinforced on recurrence; 2+ repos promote globally"
            ),
        },
        {
            "id": "sleep-consolidate",
            "number": "04",
            "title": "Sleep Consolidation",
            "tagline": "Hot memories graduate to permanent storage; stale ones archive safely",
            "accent": "violet",
            "trigger": "Debounced SessionEnd / Stop hook (or CLI: my-memory consolidate)",
            "summary": (
                "When a session ends, a fast (<5ms when clean) consolidation pass acts like human sleep: "
                "capturing rolling Git activity, promoting proven notes, and sweeping expired drafts out of search."
            ),
            "what_happens": [
                "Captures recent Git commits into projects/<project>/short/recent-activity.md",
                f"Promotes short/ notes with hits >= {PROMOTE_HITS_THRESHOLD}, decisions, rules, or #profile tags to long/ or profile/",
                "Moves expired short/ notes into archive/ (100% reversible in Git, hidden from default search)",
                "Rebuilds index.md catalog, appends to log.md timeline, and creates a local Git commit",
            ],
            "files_touched": [
                "projects/<project>/long/ (promoted)",
                "projects/<project>/archive/ (expired)",
                "index.md + log.md + git commit",
            ],
            "snippet_label": "Consolidation Pass Result",
            "snippet": (
                "$ my-memory consolidate --project my-app\n"
                "Promoted (1): short/fastapi-cors-gotcha.md -> long/gotchas/fastapi-cors-gotcha.md (hits=3)\n"
                "Archived (2): 2 expired session drafts -> archive/\n"
                "Updated: index.md, log.md, FTS5 index\n"
                "Git commit: consolidate: 1 promoted, 2 archived"
            ),
        },
        {
            "id": "handoff-sync",
            "number": "05",
            "title": "Handoff & Cross-Machine Sync",
            "tagline": "Switch agents mid-feature or switch laptops without losing context",
            "accent": "amber",
            "trigger": "MCP tool: memory_handoff · CLI: my-memory sync / dashboard",
            "summary": (
                "Because every agent speaks to the same local Markdown vault and SQLite WAL database, "
                "Claude Code can hand off directly to Codex or Antigravity — and Git syncs your vault across machines."
            ),
            "what_happens": [
                "memory_handoff writes summary + next_steps to projects/<project>/handoff.md (status: open)",
                "The next agent sees the open handoff on turn 1 and claims it (status: claimed)",
                f"SQLite WAL + busy_timeout={SQLITE_BUSY_TIMEOUT_MS}ms keeps parallel agents lock-free",
                "my-memory sync commits local edits, pulls --rebase, reindexes FTS5, and pushes to your private Git remote",
            ],
            "files_touched": [
                "projects/<project>/handoff.md",
                "~/my-memory/.git (private remote)",
                ".index/dashboard.html (live telemetry)",
            ],
            "snippet_label": "Agent Baton Pass & Private Git Sync",
            "snippet": (
                "# Claude finishes endpoints and writes handoff\n"
                "my-memory handoff my-app --action write --from-agent claude \\\n"
                "  --summary 'Auth endpoints done' --next-steps 'Add refresh tests'\n\n"
                "# Later on another laptop (or switching to Codex / Antigravity)\n"
                "my-memory sync   # commit -> pull --rebase -> reindex -> push"
            ),
        },
    ]

    layers: list[dict[str, Any]] = [
        {
            "layer": "Layer 0",
            "name": "Global Profile",
            "path": "profile/",
            "ttl": "Permanent (never expires)",
            "accent": "violet",
            "purpose": "Your cross-project preferences, coding habits, visual taste, global frictions, and 2+ repo promoted guardrails.",
            "example_files": ["profile/workflow.md", "profile/frictions/no-co-authored-by.md"],
        },
        {
            "layer": "Layer 1",
            "name": "Stack Guardrails",
            "path": "tech/<stack>/",
            "ttl": "Permanent (stack-matched)",
            "accent": "cyan",
            "purpose": "Language, framework, or engine rules injected ONLY when the active project's overview.md matches that stack.",
            "example_files": ["tech/fastapi/cors-credentials.md", "tech/python/utf8-windows-hooks.md"],
        },
        {
            "layer": "Layer 2",
            "name": "Long-Term Project",
            "path": "projects/<project>/long/",
            "ttl": "Permanent",
            "accent": "blue",
            "purpose": "Durable project knowledge: auto-generated overview.md, architecture decisions, promoted gotchas, and project frictions.",
            "example_files": ["long/overview.md", "long/decisions/", "long/gotchas/", "long/frictions/"],
        },
        {
            "layer": "Layer 3",
            "name": "Short-Term Working -> Archive",
            "path": "projects/<project>/short/",
            "ttl": f"{DEFAULT_TTL_DAYS}d TTL (+{REINFORCE_EXTEND_DAYS}d per hit)",
            "accent": "amber",
            "purpose": (
                f"Active session notes and rolling Git recent-activity.md. Notes reaching {PROMOTE_HITS_THRESHOLD} hits "
                "graduate to long/; unused drafts move reversibly to archive/."
            ),
            "example_files": ["short/recent-activity.md", "archive/2026-12-01-temp-spike.md"],
        },
    ]

    commands: list[dict[str, str]] = [
        {
            "cmd": "my-memory init --setup-agents --bootstrap",
            "desc": "Initialize ~/my-memory/, wire MCP + hooks for all agents, and import recent sessions offline.",
        },
        {
            "cmd": "my-memory how-it-works [--text | --no-open | --output guide.html]",
            "desc": "Open this interactive visual guide in your browser (or print the ASCII walkthrough in terminal).",
        },
        {
            "cmd": "my-memory dashboard",
            "desc": "Launch the live local telemetry dashboard with drift detection and 1-click Sync Now.",
        },
        {
            "cmd": "my-memory briefing --project my-app",
            "desc": "Preview the exact SessionStart briefing and Guardrails injected into an agent.",
        },
        {
            "cmd": "my-memory consolidate --dry-run",
            "desc": "Preview which short/ notes will promote to long/ or archive without writing changes.",
        },
        {
            "cmd": "my-memory sync",
            "desc": "Auto-commit local edits, pull --rebase, rebuild SQLite FTS5, and push to your private remote.",
        },
    ]

    return {
        "title": "How my-memory Works",
        "subtitle": (
            "Zero-LLM local memory for AI coding agents — Markdown + Git as single source of truth, "
            "SQLite FTS5 (WAL) as a disposable search index."
        ),
        "version": __version__,
        "constants": {
            "default_ttl_days": DEFAULT_TTL_DAYS,
            "reinforce_extend_days": REINFORCE_EXTEND_DAYS,
            "promote_hits_threshold": PROMOTE_HITS_THRESHOLD,
            "friction_promote_projects_threshold": FRICTION_PROMOTE_PROJECTS_THRESHOLD,
            "sqlite_busy_timeout_ms": SQLITE_BUSY_TIMEOUT_MS,
        },
        "agents": [
            {"name": "Claude Code", "config": "~/.claude.json · settings.json · CLAUDE.md", "accent": "violet"},
            {"name": "Codex", "config": "~/.codex/config.toml · hooks.json · AGENTS.md", "accent": "blue"},
            {"name": "Antigravity", "config": "~/.gemini/config/mcp_config.json · hooks.json", "accent": "cyan"},
        ],
        "stages": stages,
        "layers": layers,
        "friction_routing": friction_routing,
        "commands": commands,
    }


def render_how_it_works_text(data: dict[str, Any] | None = None) -> str:
    """Render a clean, UTF-8 terminal guide with an ASCII flow diagram."""
    guide = data or build_how_it_works_data()
    c = guide["constants"]

    lines: list[str] = [
        f"======================================================================",
        f"  {guide['title']} (v{guide['version']})",
        f"  {guide['subtitle']}",
        f"======================================================================",
        "",
        "ARCHITECTURE AT A GLANCE",
        "------------------------",
        "  [ Claude Code ]     [ Codex ]     [ Antigravity ]",
        "         \\                |                /",
        "          +---- SessionStart / SessionEnd Hooks ----+",
        "          +---- Single stdio MCP (my-memory mcp) ---+",
        "                          |",
        "                          v",
        "   (1) Wake Up -> (2) Work & Reinforce -> (3) Frustration Learning",
        "                         -> (4) Sleep Consolidate -> (5) Handoff & Sync",
        "                          |",
        "          +---------------+-----------------------+",
        "          v                                       v",
        "  ~/my-memory/ (Markdown + Git)         .index/memory.sqlite",
        "   - profile/         (Layer 0 global)   - SQLite FTS5 + BM25",
        "   - tech/<stack>/    (Layer 1 stack)    - WAL + busy_timeout=5000ms",
        "   - projects/<p>/long/   (Layer 2)      - Disposable (gitignored)",
        "   - projects/<p>/short/  (Layer 3)      - Rebuild <1s: my-memory reindex",
        "     -> archive/ (expired, reversible)",
        "",
        "THE 5-STAGE MEMORY LIFECYCLE",
        "----------------------------",
    ]

    for stage in guide["stages"]:
        lines.append(f"  [{stage['number']}] {stage['title']} — {stage['tagline']}")
        lines.append(f"      Trigger: {stage['trigger']}")
        for bullet in stage["what_happens"]:
            lines.append(f"        * {bullet}")
        lines.append("")

    lines.extend(
        [
            "MEMORY RETENTION & PROMOTION RULES",
            "----------------------------------",
            f"  * Short-term TTL:     {c['default_ttl_days']} days by default",
            f"  * Usage reinforce:    hits += 1 and TTL +{c['reinforce_extend_days']}d on every search/read",
            f"  * Auto-promotion:     hits >= {c['promote_hits_threshold']} (or decision/rule/#profile) -> long/ or profile/",
            f"  * Frustration promo:  same project friction in {c['friction_promote_projects_threshold']}+ repos -> profile/frictions/",
            "",
            "FRUSTRATION ROUTING (memory_record_friction)",
            "--------------------------------------------",
        ]
    )

    for row in guide["friction_routing"]:
        lines.append(f"  - {row['category']:<14} [{row['scope']:<7}] -> {row['destination']}")

    lines.extend(["", "ESSENTIAL COMMANDS", "------------------"])
    for item in guide["commands"]:
        lines.append(f"  $ {item['cmd']}")
        lines.append(f"      {item['desc']}")

    lines.extend(
        [
            "",
            "Tip: Run `my-memory how-it-works` (without --text) to open the interactive visual guide in your browser.",
        ]
    )
    return "\n".join(lines)


def render_how_it_works_html(data: dict[str, Any] | None = None) -> str:
    """Render a polished, standalone dark-theme interactive HTML guide (zero green)."""
    guide = data or build_how_it_works_data()
    safe_json = json.dumps(guide, ensure_ascii=False).replace("</", "<\\/")
    return _HOW_IT_WORKS_HTML_TEMPLATE.replace("__GUIDE_JSON__", safe_json)


def write_how_it_works_html(vault_dir: Path, *, output_path: Path | None = None) -> Path:
    """Write the standalone interactive How It Works HTML file and return its resolved path."""
    vault_resolved = vault_dir.resolve()
    target = (output_path or (vault_resolved / INDEX_DIR_NAME / "how-it-works.html")).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_how_it_works_html(), encoding="utf-8")
    return target


_HOW_IT_WORKS_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>How my-memory Works — Interactive Architecture Guide</title>
  <style>
    :root {
      --bg-0: #070911;
      --bg-1: #0d1221;
      --bg-2: #131a2f;
      --bg-3: #1b2440;
      --border: rgba(255, 255, 255, 0.08);
      --border-strong: rgba(255, 255, 255, 0.16);
      --text-0: #f4f7ff;
      --text-1: #b8c4e0;
      --text-2: #7e8db0;

      /* Palette: dark obsidian + electric blue, violet, indigo, cyan, amber, rose (zero green) */
      --cyan: #22d3ee;
      --blue: #60a5fa;
      --indigo: #818cf8;
      --violet: #a78bfa;
      --amber: #fbbf24;
      --rose: #fb7185;

      --radius-sm: 12px;
      --radius-md: 18px;
      --radius-lg: 24px;
      --shadow: 0 18px 46px rgba(0, 0, 0, 0.45);
      --sans: -apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, Helvetica, Arial, sans-serif;
      --mono: 'JetBrains Mono', 'Fira Code', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    html {
      scroll-behavior: smooth;
      background: var(--bg-0);
      color: var(--text-0);
      font-family: var(--sans);
      line-height: 1.6;
    }
    body {
      min-height: 100vh;
      background:
        radial-gradient(960px 520px at 12% -6%, rgba(96, 165, 250, 0.16), transparent 62%),
        radial-gradient(880px 520px at 88% 4%, rgba(167, 139, 250, 0.16), transparent 60%),
        radial-gradient(760px 480px at 50% 102%, rgba(251, 113, 133, 0.09), transparent 62%),
        var(--bg-0);
    }

    /* Sticky Top Nav */
    .topbar {
      position: sticky;
      top: 0;
      z-index: 50;
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      background: rgba(7, 9, 17, 0.8);
      border-bottom: 1px solid var(--border);
    }
    .topbar-inner {
      max-width: 1220px;
      margin: 0 auto;
      padding: 13px 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 760;
      font-size: 0.98rem;
      letter-spacing: -0.02em;
      color: var(--text-0);
      text-decoration: none;
    }
    .brand-dot {
      width: 11px;
      height: 11px;
      border-radius: 50%;
      background: linear-gradient(135deg, var(--cyan), var(--violet));
      box-shadow: 0 0 16px rgba(96, 165, 250, 0.75);
    }
    .ver-pill {
      font-family: var(--mono);
      font-size: 0.72rem;
      color: var(--text-1);
      background: rgba(255, 255, 255, 0.06);
      border: 1px solid var(--border);
      padding: 2px 9px;
      border-radius: 999px;
    }
    .nav {
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }
    .nav a {
      color: var(--text-1);
      text-decoration: none;
      font-size: 0.84rem;
      font-weight: 500;
      padding: 6px 13px;
      border-radius: 999px;
      transition: background 0.18s ease, color 0.18s ease;
    }
    .nav a:hover {
      color: var(--text-0);
      background: rgba(255, 255, 255, 0.08);
    }

    .container {
      max-width: 1220px;
      margin: 0 auto;
      padding: 40px 24px 92px;
    }

    /* Hero */
    .hero {
      text-align: center;
      max-width: 860px;
      margin: 8px auto 42px;
    }
    .kicker {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-family: var(--mono);
      font-size: 0.75rem;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--cyan);
      background: rgba(34, 211, 238, 0.1);
      border: 1px solid rgba(34, 211, 238, 0.3);
      padding: 5px 14px;
      border-radius: 999px;
      margin-bottom: 18px;
    }
    .hero h1 {
      font-size: clamp(2rem, 4.2vw, 3.1rem);
      font-weight: 820;
      letter-spacing: -0.035em;
      line-height: 1.12;
      background: linear-gradient(135deg, #ffffff 10%, #c7d7ff 55%, #c4b5fd 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      margin-bottom: 16px;
    }
    .hero p {
      color: var(--text-1);
      font-size: 1.04rem;
      max-width: 720px;
      margin: 0 auto 24px;
    }
    .hero-pills {
      display: flex;
      justify-content: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-family: var(--mono);
      font-size: 0.76rem;
      font-weight: 600;
      padding: 6px 13px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: rgba(19, 26, 47, 0.85);
      color: var(--text-0);
    }
    .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
    .dot-cyan { background: var(--cyan); }
    .dot-blue { background: var(--blue); }
    .dot-violet { background: var(--violet); }
    .dot-amber { background: var(--amber); }
    .dot-rose { background: var(--rose); }

    section { margin-top: 52px; }
    .sec-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 18px;
    }
    .sec-head .tag {
      font-family: var(--mono);
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      color: var(--indigo);
      margin-bottom: 4px;
    }
    .sec-head h2 {
      font-size: 1.5rem;
      font-weight: 780;
      letter-spacing: -0.025em;
    }
    .sec-head p {
      font-size: 0.9rem;
      color: var(--text-2);
      max-width: 540px;
    }

    .panel {
      background: linear-gradient(180deg, rgba(19, 26, 47, 0.92), rgba(13, 18, 33, 0.95));
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      padding: 22px;
      box-shadow: var(--shadow);
    }

    /* Interactive Architecture SVG */
    .diagram-wrap {
      overflow-x: auto;
      border-radius: var(--radius-md);
    }
    .diagram-wrap svg {
      width: 100%;
      height: auto;
      display: block;
    }
    .svg-stage-node {
      cursor: pointer;
      transition: opacity 0.18s ease, transform 0.18s ease;
    }
    .svg-stage-node:hover rect.node-box {
      stroke-width: 2.2;
      filter: brightness(1.14);
    }
    .diagram-hint {
      margin-top: 12px;
      text-align: center;
      font-family: var(--mono);
      font-size: 0.76rem;
      color: var(--text-2);
    }

    /* Lifecycle Stepper */
    .stage-tabs {
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 18px;
    }
    @media (max-width: 900px) {
      .stage-tabs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    .stage-tab {
      text-align: left;
      background: var(--bg-1);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      padding: 13px 14px;
      color: var(--text-1);
      cursor: pointer;
      transition: all 0.18s ease;
      font-family: inherit;
    }
    .stage-tab:hover {
      border-color: var(--border-strong);
      transform: translateY(-1px);
    }
    .stage-tab .st-num {
      font-family: var(--mono);
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      display: block;
      margin-bottom: 4px;
    }
    .stage-tab .st-name {
      font-size: 0.9rem;
      font-weight: 700;
      color: var(--text-0);
      display: block;
    }
    .stage-tab.active {
      background: var(--bg-2);
      box-shadow: 0 10px 26px rgba(0, 0, 0, 0.35);
    }
    .stage-tab.active[data-accent="cyan"] { border-color: rgba(34, 211, 238, 0.65); }
    .stage-tab.active[data-accent="blue"] { border-color: rgba(96, 165, 250, 0.65); }
    .stage-tab.active[data-accent="rose"] { border-color: rgba(251, 113, 133, 0.65); }
    .stage-tab.active[data-accent="violet"] { border-color: rgba(167, 139, 250, 0.65); }
    .stage-tab.active[data-accent="amber"] { border-color: rgba(251, 191, 36, 0.65); }

    .stage-detail {
      display: grid;
      grid-template-columns: 1.15fr 1fr;
      gap: 20px;
      align-items: start;
    }
    @media (max-width: 900px) {
      .stage-detail { grid-template-columns: 1fr; }
    }
    .stage-meta-pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-family: var(--mono);
      font-size: 0.74rem;
      font-weight: 600;
      padding: 4px 12px;
      border-radius: 999px;
      margin-bottom: 12px;
    }
    .stage-detail h3 {
      font-size: 1.38rem;
      font-weight: 780;
      letter-spacing: -0.02em;
      margin-bottom: 6px;
    }
    .stage-tagline {
      color: var(--text-1);
      font-size: 0.95rem;
      margin-bottom: 14px;
    }
    .stage-summary {
      color: var(--text-1);
      font-size: 0.92rem;
      margin-bottom: 16px;
    }
    .bullet-list {
      list-style: none;
      display: grid;
      gap: 8px;
      margin-bottom: 18px;
    }
    .bullet-list li {
      position: relative;
      padding-left: 18px;
      font-size: 0.89rem;
      color: var(--text-0);
    }
    .bullet-list li::before {
      content: "";
      position: absolute;
      left: 0;
      top: 9px;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--indigo);
    }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
    }
    .chip {
      font-family: var(--mono);
      font-size: 0.73rem;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid var(--border);
      color: var(--text-1);
    }

    .code-card {
      background: #080b14;
      border: 1px solid var(--border-strong);
      border-radius: var(--radius-md);
      overflow: hidden;
    }
    .code-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 10px 14px;
      background: rgba(255, 255, 255, 0.03);
      border-bottom: 1px solid var(--border);
      font-family: var(--mono);
      font-size: 0.74rem;
      color: var(--text-2);
    }
    .code-card pre {
      padding: 16px;
      overflow-x: auto;
      font-family: var(--mono);
      font-size: 0.8rem;
      line-height: 1.58;
      color: #dbe6ff;
    }
    .stepper-controls {
      margin-top: 16px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      border-top: 1px solid var(--border);
      padding-top: 14px;
    }
    .btn {
      font-family: var(--mono);
      font-size: 0.78rem;
      font-weight: 600;
      padding: 8px 15px;
      border-radius: 999px;
      border: 1px solid var(--border-strong);
      background: var(--bg-2);
      color: var(--text-0);
      cursor: pointer;
      transition: all 0.16s ease;
    }
    .btn:hover { background: var(--bg-3); border-color: rgba(129, 140, 248, 0.6); }
    .btn-primary {
      background: linear-gradient(135deg, rgba(96, 165, 250, 0.28), rgba(167, 139, 250, 0.32));
      border-color: rgba(167, 139, 250, 0.55);
    }

    /* Frustration Router Explorer */
    .cat-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 18px;
    }
    .cat-pill {
      font-family: var(--mono);
      font-size: 0.78rem;
      font-weight: 600;
      padding: 7px 14px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-1);
      color: var(--text-1);
      cursor: pointer;
      transition: all 0.16s ease;
    }
    .cat-pill:hover { border-color: var(--border-strong); color: var(--text-0); }
    .cat-pill.active[data-accent="violet"] {
      background: rgba(167, 139, 250, 0.18);
      border-color: rgba(167, 139, 250, 0.65);
      color: #ddd6fe;
    }
    .cat-pill.active[data-accent="cyan"] {
      background: rgba(34, 211, 238, 0.16);
      border-color: rgba(34, 211, 238, 0.65);
      color: #a5f3fc;
    }
    .cat-pill.active[data-accent="rose"] {
      background: rgba(251, 113, 133, 0.16);
      border-color: rgba(251, 113, 133, 0.65);
      color: #fecdd3;
    }
    .router-grid {
      display: grid;
      grid-template-columns: 1.25fr 1fr;
      gap: 18px;
    }
    @media (max-width: 860px) { .router-grid { grid-template-columns: 1fr; } }
    .router-box {
      background: var(--bg-1);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      padding: 18px;
    }
    .kv {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      padding: 9px 0;
      border-bottom: 1px solid rgba(255, 255, 255, 0.06);
      font-size: 0.87rem;
    }
    .kv:last-child { border-bottom: none; padding-bottom: 0; }
    .kv-k { color: var(--text-2); font-family: var(--mono); font-size: 0.76rem; }
    .kv-v { color: var(--text-0); text-align: right; font-weight: 550; }
    .kv-v.mono { font-family: var(--mono); font-size: 0.8rem; color: var(--cyan); }

    /* Vault Layers & Reinforcement Simulator */
    .layers-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }
    @media (max-width: 820px) { .layers-grid { grid-template-columns: 1fr; } }
    .layer-card {
      background: var(--bg-1);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      padding: 18px;
    }
    .layer-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 8px;
    }
    .layer-path {
      font-family: var(--mono);
      font-size: 0.98rem;
      font-weight: 720;
      color: var(--text-0);
    }
    .layer-ttl {
      font-family: var(--mono);
      font-size: 0.72rem;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.06);
      color: var(--text-1);
    }
    .layer-card p {
      font-size: 0.88rem;
      color: var(--text-1);
      margin-bottom: 12px;
    }

    .sim-card {
      background: linear-gradient(135deg, rgba(27, 36, 64, 0.88), rgba(15, 21, 38, 0.95));
      border: 1px solid rgba(96, 165, 250, 0.36);
      border-radius: var(--radius-md);
      padding: 18px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 18px;
      flex-wrap: wrap;
    }
    .sim-bar-track {
      width: 220px;
      height: 10px;
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.08);
      overflow: hidden;
      margin-top: 8px;
    }
    .sim-bar-fill {
      height: 100%;
      width: 33%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--cyan), var(--blue), var(--violet));
      transition: width 0.25s ease;
    }

    /* CLI Commands */
    .cmd-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }
    @media (max-width: 820px) { .cmd-grid { grid-template-columns: 1fr; } }
    .cmd-card {
      background: var(--bg-1);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      padding: 15px 16px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .cmd-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }
    .cmd-code {
      font-family: var(--mono);
      font-size: 0.8rem;
      color: var(--cyan);
      word-break: break-word;
    }
    .copy-btn {
      font-family: var(--mono);
      font-size: 0.7rem;
      padding: 4px 10px;
      border-radius: 999px;
      border: 1px solid var(--border-strong);
      background: rgba(255, 255, 255, 0.04);
      color: var(--text-1);
      cursor: pointer;
      flex-shrink: 0;
    }
    .copy-btn:hover { color: var(--text-0); border-color: var(--blue); }
    .cmd-desc { font-size: 0.85rem; color: var(--text-1); }

    footer {
      margin-top: 56px;
      text-align: center;
      color: var(--text-2);
      font-size: 0.82rem;
      font-family: var(--mono);
    }

    /* Accent Helpers */
    .ac-cyan { color: var(--cyan); background: rgba(34, 211, 238, 0.14); border: 1px solid rgba(34, 211, 238, 0.35); }
    .ac-blue { color: var(--blue); background: rgba(96, 165, 250, 0.14); border: 1px solid rgba(96, 165, 250, 0.35); }
    .ac-rose { color: var(--rose); background: rgba(251, 113, 133, 0.14); border: 1px solid rgba(251, 113, 133, 0.38); }
    .ac-violet { color: var(--violet); background: rgba(167, 139, 250, 0.14); border: 1px solid rgba(167, 139, 250, 0.38); }
    .ac-amber { color: var(--amber); background: rgba(251, 191, 36, 0.14); border: 1px solid rgba(251, 191, 36, 0.38); }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="#top">
        <span class="brand-dot"></span>
        <span>my-memory</span>
        <span class="ver-pill" id="ver-pill">v0.6.0</span>
      </a>
      <nav class="nav">
        <a href="#architecture">Architecture</a>
        <a href="#lifecycle">5-Stage Loop</a>
        <a href="#frustrations">Frustration Router</a>
        <a href="#layers">Vault &amp; FTS5</a>
        <a href="#commands">CLI Reference</a>
      </nav>
    </div>
  </header>

  <main class="container" id="top">
    <div class="hero">
      <div class="kicker">Interactive System Walkthrough</div>
      <h1>How my-memory Works</h1>
      <p id="hero-subtitle"></p>
      <div class="hero-pills">
        <span class="pill"><span class="dot dot-cyan"></span>Zero LLMs &amp; API Keys</span>
        <span class="pill"><span class="dot dot-violet"></span>No Background Daemons</span>
        <span class="pill"><span class="dot dot-blue"></span>Markdown + Git Truth</span>
        <span class="pill"><span class="dot dot-rose"></span>Frustration Guardrails</span>
        <span class="pill"><span class="dot dot-amber"></span>Claude · Codex · Antigravity</span>
      </div>
    </div>

    <!-- 1. Visual Architecture -->
    <section id="architecture">
      <div class="sec-head">
        <div>
          <div class="tag">01 · System Blueprint</div>
          <h2>Everything connects to one local vault</h2>
        </div>
        <p>Click any step inside the 5-stage lifecycle diagram to inspect how hooks, MCP tools, and storage collaborate.</p>
      </div>
      <div class="panel">
        <div class="diagram-wrap">
          <svg viewBox="0 0 1200 470" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="my-memory interactive architecture diagram">
            <defs>
              <linearGradient id="g-panel" x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stop-color="#141c33"/>
                <stop offset="100%" stop-color="#0d1324"/>
              </linearGradient>
              <linearGradient id="g-bus" x1="0%" y1="0%" x2="100%" y2="0%">
                <stop offset="0%" stop-color="#22d3ee" stop-opacity="0.4"/>
                <stop offset="50%" stop-color="#818cf8" stop-opacity="0.55"/>
                <stop offset="100%" stop-color="#fb7185" stop-opacity="0.4"/>
              </linearGradient>
              <marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M0 1 L10 5 L0 9 z" fill="#7c8db5"/>
              </marker>
            </defs>

            <!-- Agents Row -->
            <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif">
              <rect x="12" y="12" width="376" height="62" rx="15" fill="url(#g-panel)" stroke="rgba(167,139,250,0.45)"/>
              <rect x="26" y="25" width="8" height="36" rx="4" fill="#a78bfa"/>
              <text x="46" y="39" fill="#f4f7ff" font-size="14" font-weight="700">Claude Code</text>
              <text x="46" y="57" fill="#9ba8c7" font-size="11" font-family="ui-monospace, monospace">~/.claude.json · settings.json · CLAUDE.md</text>

              <rect x="412" y="12" width="376" height="62" rx="15" fill="url(#g-panel)" stroke="rgba(96,165,250,0.45)"/>
              <rect x="426" y="25" width="8" height="36" rx="4" fill="#60a5fa"/>
              <text x="446" y="39" fill="#f4f7ff" font-size="14" font-weight="700">Codex</text>
              <text x="446" y="57" fill="#9ba8c7" font-size="11" font-family="ui-monospace, monospace">~/.codex/config.toml · hooks.json · AGENTS.md</text>

              <rect x="812" y="12" width="376" height="62" rx="15" fill="url(#g-panel)" stroke="rgba(34,211,238,0.45)"/>
              <rect x="826" y="25" width="8" height="36" rx="4" fill="#22d3ee"/>
              <text x="846" y="39" fill="#f4f7ff" font-size="14" font-weight="700">Antigravity</text>
              <text x="846" y="57" fill="#9ba8c7" font-size="11" font-family="ui-monospace, monospace">~/.gemini/config/mcp_config.json · hooks.json</text>

              <!-- Bus -->
              <line x1="200" y1="74" x2="200" y2="96" stroke="#a78bfa" stroke-width="1.5" stroke-dasharray="4 3"/>
              <line x1="600" y1="74" x2="600" y2="96" stroke="#60a5fa" stroke-width="1.5" stroke-dasharray="4 3"/>
              <line x1="1000" y1="74" x2="1000" y2="96" stroke="#22d3ee" stroke-width="1.5" stroke-dasharray="4 3"/>
              <rect x="88" y="96" width="1024" height="32" rx="16" fill="#11182c" stroke="url(#g-bus)" stroke-width="1.3"/>
              <text x="600" y="116" text-anchor="middle" fill="#dbe6ff" font-size="11.5" font-family="ui-monospace, monospace">
                Lifecycle Hooks (SessionStart / SessionEnd)  ·  Single stdio MCP (my-memory mcp)  ·  Agent Baton (handoff.md)
              </text>
              <line x1="600" y1="128" x2="600" y2="152" stroke="#818cf8" stroke-width="1.8" marker-end="url(#arr)"/>

              <!-- 5 Clickable Stage Nodes -->
              <g class="svg-stage-node" data-jump="wake-up" transform="translate(12, 156)">
                <rect class="node-box" width="218" height="120" rx="15" fill="url(#g-panel)" stroke="rgba(34,211,238,0.5)"/>
                <text x="16" y="26" fill="#22d3ee" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">01 · WAKE UP</text>
                <text x="16" y="48" fill="#f4f7ff" font-size="13.5" font-weight="700">Briefing &amp; Guardrails</text>
                <text x="16" y="70" fill="#a8b6d6" font-size="11">SessionStart detects repo,</text>
                <text x="16" y="86" fill="#a8b6d6" font-size="11">injects stack Guardrails &amp;</text>
                <text x="16" y="102" fill="#67e8f9" font-size="10.5" font-family="ui-monospace, monospace">overview + handoff</text>
              </g>
              <line x1="234" y1="216" x2="248" y2="216" stroke="#7c8db5" stroke-width="1.7" marker-end="url(#arr)"/>

              <g class="svg-stage-node" data-jump="work-reinforce" transform="translate(252, 156)">
                <rect class="node-box" width="218" height="120" rx="15" fill="url(#g-panel)" stroke="rgba(96,165,250,0.5)"/>
                <text x="16" y="26" fill="#60a5fa" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">02 · WORK</text>
                <text x="16" y="48" fill="#f4f7ff" font-size="13.5" font-weight="700">Search &amp; Reinforce</text>
                <text x="16" y="70" fill="#a8b6d6" font-size="11">BM25 search &amp; reads bump</text>
                <text x="16" y="86" fill="#93c5fd" font-size="10.5" font-family="ui-monospace, monospace">hits += 1 · TTL +7d</text>
                <text x="16" y="102" fill="#a8b6d6" font-size="11">Rules saved immediately</text>
              </g>
              <line x1="474" y1="216" x2="488" y2="216" stroke="#7c8db5" stroke-width="1.7" marker-end="url(#arr)"/>

              <g class="svg-stage-node" data-jump="frustration-learning" transform="translate(492, 156)">
                <rect class="node-box" width="218" height="120" rx="15" fill="url(#g-panel)" stroke="rgba(251,113,133,0.52)"/>
                <text x="16" y="26" fill="#fb7185" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">03 · LEARN</text>
                <text x="16" y="48" fill="#f4f7ff" font-size="13.5" font-weight="700">Frustration Router</text>
                <text x="16" y="70" fill="#a8b6d6" font-size="11">9 categories route to</text>
                <text x="16" y="86" fill="#fda4af" font-size="10.5" font-family="ui-monospace, monospace">profile / tech / long</text>
                <text x="16" y="102" fill="#a8b6d6" font-size="11">2+ repos promote globally</text>
              </g>
              <line x1="714" y1="216" x2="728" y2="216" stroke="#7c8db5" stroke-width="1.7" marker-end="url(#arr)"/>

              <g class="svg-stage-node" data-jump="sleep-consolidate" transform="translate(732, 156)">
                <rect class="node-box" width="218" height="120" rx="15" fill="url(#g-panel)" stroke="rgba(167,139,250,0.52)"/>
                <text x="16" y="26" fill="#a78bfa" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">04 · SLEEP</text>
                <text x="16" y="48" fill="#f4f7ff" font-size="13.5" font-weight="700">Consolidate Pass</text>
                <text x="16" y="70" fill="#c4b5fd" font-size="10.5" font-family="ui-monospace, monospace">hits &gt;= 3 → long/profile</text>
                <text x="16" y="86" fill="#a8b6d6" font-size="11">Expired → archive/ (safe)</text>
                <text x="16" y="102" fill="#a8b6d6" font-size="11">index.md + git commit</text>
              </g>
              <line x1="954" y1="216" x2="968" y2="216" stroke="#7c8db5" stroke-width="1.7" marker-end="url(#arr)"/>

              <g class="svg-stage-node" data-jump="handoff-sync" transform="translate(972, 156)">
                <rect class="node-box" width="216" height="120" rx="15" fill="url(#g-panel)" stroke="rgba(251,191,36,0.5)"/>
                <text x="16" y="26" fill="#fbbf24" font-size="10.5" font-weight="700" font-family="ui-monospace, monospace">05 · SYNC</text>
                <text x="16" y="48" fill="#f4f7ff" font-size="13.5" font-weight="700">Handoff &amp; Git Sync</text>
                <text x="16" y="70" fill="#a8b6d6" font-size="11">Switch agents via baton</text>
                <text x="16" y="86" fill="#fcd34d" font-size="10.5" font-family="ui-monospace, monospace">my-memory sync</text>
                <text x="16" y="102" fill="#a8b6d6" font-size="11">pull --rebase · reindex</text>
              </g>

              <!-- Storage Split -->
              <line x1="390" y1="276" x2="390" y2="306" stroke="#60a5fa" stroke-width="1.6" marker-end="url(#arr)"/>
              <line x1="985" y1="276" x2="985" y2="306" stroke="#22d3ee" stroke-width="1.6" marker-end="url(#arr)"/>

              <rect x="12" y="310" width="760" height="146" rx="18" fill="url(#g-panel)" stroke="rgba(96,165,250,0.4)"/>
              <text x="30" y="336" fill="#93c5fd" font-size="11" font-weight="700" font-family="ui-monospace, monospace">SOURCE OF TRUTH · ~/my-memory/ (PLAIN MARKDOWN + GIT)</text>
              <rect x="30" y="352" width="170" height="84" rx="12" fill="#101628" stroke="rgba(167,139,250,0.4)"/>
              <text x="42" y="374" fill="#a78bfa" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace">profile/</text>
              <text x="42" y="394" fill="#a8b6d6" font-size="10.5">Global rules &amp; promoted</text>
              <text x="42" y="410" fill="#a8b6d6" font-size="10.5">frictions · Permanent</text>

              <rect x="214" y="352" width="170" height="84" rx="12" fill="#101628" stroke="rgba(34,211,238,0.4)"/>
              <text x="226" y="374" fill="#22d3ee" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace">tech/&lt;stack&gt;/</text>
              <text x="226" y="394" fill="#a8b6d6" font-size="10.5">Stack guardrails · Only</text>
              <text x="226" y="410" fill="#a8b6d6" font-size="10.5">injected on match</text>

              <rect x="398" y="352" width="170" height="84" rx="12" fill="#101628" stroke="rgba(96,165,250,0.4)"/>
              <text x="410" y="374" fill="#60a5fa" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace">long/</text>
              <text x="410" y="394" fill="#a8b6d6" font-size="10.5">overview.md, decisions,</text>
              <text x="410" y="410" fill="#a8b6d6" font-size="10.5">gotchas &amp; frictions</text>

              <rect x="582" y="352" width="172" height="84" rx="12" fill="#101628" stroke="rgba(251,191,36,0.4)"/>
              <text x="594" y="374" fill="#fbbf24" font-size="11.5" font-weight="700" font-family="ui-monospace, monospace">short/ → archive/</text>
              <text x="594" y="394" fill="#a8b6d6" font-size="10.5">7d TTL + Git activity ·</text>
              <text x="594" y="410" fill="#a8b6d6" font-size="10.5">Hot promotes, cold safe</text>

              <!-- Bidirectional link -->
              <line x1="776" y1="378" x2="812" y2="378" stroke="#60a5fa" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr)"/>
              <line x1="814" y1="394" x2="778" y2="394" stroke="#22d3ee" stroke-width="1.6" stroke-dasharray="4 3" marker-end="url(#arr)"/>

              <rect x="820" y="310" width="368" height="146" rx="18" fill="url(#g-panel)" stroke="rgba(34,211,238,0.45)" stroke-dasharray="6 4"/>
              <text x="840" y="336" fill="#22d3ee" font-size="11" font-weight="700" font-family="ui-monospace, monospace">DERIVED INDEX · .index/memory.sqlite</text>
              <text x="840" y="366" fill="#f4f7ff" font-size="12.5" font-weight="700">SQLite FTS5 (BM25) + WAL Mode</text>
              <text x="840" y="390" fill="#a8b6d6" font-size="11">Concurrent multi-agent safe (busy_timeout=5000ms)</text>
              <text x="840" y="412" fill="#a8b6d6" font-size="11">Gitignored &amp; 100% disposable — delete anytime</text>
              <text x="840" y="436" fill="#67e8f9" font-size="11" font-family="ui-monospace, monospace">my-memory reindex → rebuilds in &lt;1s</text>
            </g>
          </svg>
        </div>
        <div class="diagram-hint">Tip: click any card in the 5-stage lifecycle above to jump straight to its interactive breakdown below.</div>
      </div>
    </section>

    <!-- 2. Interactive 5-Stage Lifecycle -->
    <section id="lifecycle">
      <div class="sec-head">
        <div>
          <div class="tag">02 · A Day in the Life of a Memory</div>
          <h2>Walk through all 5 automatic stages</h2>
        </div>
        <p>Use the tabs below (or Left/Right arrow keys) to trace how a memory is born, reinforced, promoted, and shared.</p>
      </div>
      <div class="panel">
        <div class="stage-tabs" id="stage-tabs"></div>
        <div class="stage-detail" id="stage-detail"></div>
        <div class="stepper-controls">
          <button class="btn" id="btn-prev" type="button">← Previous Stage</button>
          <span class="ver-pill" id="stage-counter">Stage 1 of 5</span>
          <button class="btn btn-primary" id="btn-next" type="button">Next Stage →</button>
        </div>
      </div>
    </section>

    <!-- 3. Interactive Frustration Router -->
    <section id="frustrations">
      <div class="sec-head">
        <div>
          <div class="tag">03 · Structured Frustration Learning</div>
          <h2>Turn every correction into a permanent guardrail</h2>
        </div>
        <p>Select any of the 9 categories to see where it routes, when it injects, and how recurrence promotes it globally.</p>
      </div>
      <div class="panel">
        <div class="cat-pills" id="cat-pills"></div>
        <div class="router-grid" id="router-detail"></div>
      </div>
    </section>

    <!-- 4. Vault Layers + Reinforcement Simulator -->
    <section id="layers">
      <div class="sec-head">
        <div>
          <div class="tag">04 · Storage &amp; Decay</div>
          <h2>4 Markdown layers + 1 disposable FTS5 index</h2>
        </div>
        <p>Useful knowledge self-promotes; one-off session notes expire cleanly into reversible Git archive.</p>
      </div>
      <div class="layers-grid" id="layers-grid"></div>
      <div class="sim-card">
        <div>
          <div style="font-family:var(--mono);font-size:0.74rem;color:var(--cyan);margin-bottom:4px;">INTERACTIVE REINFORCEMENT SIMULATOR</div>
          <div style="font-weight:720;font-size:1.02rem;" id="sim-title">short/2026-12-20-fastapi-cors-gotcha.md</div>
          <div style="font-size:0.86rem;color:var(--text-1);margin-top:4px;" id="sim-status">
            Hits: 1 / 3 · TTL remaining: 7 days · Tier: short/
          </div>
          <div class="sim-bar-track"><div class="sim-bar-fill" id="sim-bar"></div></div>
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;">
          <button class="btn btn-primary" id="sim-hit" type="button">Simulate Search / Read (+1 Hit, +7d)</button>
          <button class="btn" id="sim-reset" type="button">Reset</button>
        </div>
      </div>
    </section>

    <!-- 5. Essential CLI Commands -->
    <section id="commands">
      <div class="sec-head">
        <div>
          <div class="tag">05 · Quick Reference</div>
          <h2>Essential CLI commands</h2>
        </div>
        <p>Every command supports <code style="font-family:var(--mono);color:var(--cyan);">--vault &lt;path&gt;</code> and <code style="font-family:var(--mono);color:var(--cyan);">--json</code>.</p>
      </div>
      <div class="cmd-grid" id="cmd-grid"></div>
    </section>

    <footer>
      my-memory · Generated locally via `my-memory how-it-works` · Zero telemetry · 100% offline
    </footer>
  </main>

  <script>
    const GUIDE = __GUIDE_JSON__;
    let currentStage = 0;
    let currentCat = 0;
    let simHits = 1;
    let simTtl = GUIDE.constants.default_ttl_days;

    document.getElementById('ver-pill').textContent = 'v' + GUIDE.version;
    document.getElementById('hero-subtitle').textContent = GUIDE.subtitle;

    function esc(str) {
      return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function renderStageTabs() {
      const wrap = document.getElementById('stage-tabs');
      wrap.innerHTML = GUIDE.stages.map((s, idx) => `
        <button class="stage-tab ${idx === currentStage ? 'active' : ''}" data-idx="${idx}" data-accent="${esc(s.accent)}" type="button">
          <span class="st-num" style="color:var(--${esc(s.accent)})">STEP ${esc(s.number)}</span>
          <span class="st-name">${esc(s.title)}</span>
        </button>
      `).join('');
      wrap.querySelectorAll('.stage-tab').forEach((btn) => {
        btn.addEventListener('click', () => {
          currentStage = Number(btn.dataset.idx);
          renderLifecycle();
        });
      });
    }

    function renderLifecycle() {
      renderStageTabs();
      const s = GUIDE.stages[currentStage];
      const detail = document.getElementById('stage-detail');
      detail.innerHTML = `
        <div>
          <div class="stage-meta-pill ac-${esc(s.accent)}">STEP ${esc(s.number)} · ${esc(s.trigger)}</div>
          <h3>${esc(s.title)}</h3>
          <div class="stage-tagline">${esc(s.tagline)}</div>
          <p class="stage-summary">${esc(s.summary)}</p>
          <ul class="bullet-list">
            ${s.what_happens.map((b) => `<li>${esc(b)}</li>`).join('')}
          </ul>
          <div style="font-family:var(--mono);font-size:0.72rem;color:var(--text-2);margin-bottom:7px;">FILES &amp; LAYERS TOUCHED</div>
          <div class="chips">${s.files_touched.map((f) => `<span class="chip">${esc(f)}</span>`).join('')}</div>
        </div>
        <div class="code-card">
          <div class="code-head">
            <span>${esc(s.snippet_label)}</span>
            <span style="color:var(--${esc(s.accent)})">live example</span>
          </div>
          <pre><code>${esc(s.snippet)}</code></pre>
        </div>
      `;
      document.getElementById('stage-counter').textContent = `Stage ${currentStage + 1} of ${GUIDE.stages.length}`;
    }

    document.getElementById('btn-prev').addEventListener('click', () => {
      currentStage = (currentStage - 1 + GUIDE.stages.length) % GUIDE.stages.length;
      renderLifecycle();
    });
    document.getElementById('btn-next').addEventListener('click', () => {
      currentStage = (currentStage + 1) % GUIDE.stages.length;
      renderLifecycle();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowRight') {
        currentStage = (currentStage + 1) % GUIDE.stages.length;
        renderLifecycle();
      } else if (e.key === 'ArrowLeft') {
        currentStage = (currentStage - 1 + GUIDE.stages.length) % GUIDE.stages.length;
        renderLifecycle();
      }
    });

    document.querySelectorAll('.svg-stage-node').forEach((node) => {
      node.addEventListener('click', () => {
        const targetId = node.getAttribute('data-jump');
        const idx = GUIDE.stages.findIndex((s) => s.id === targetId);
        if (idx >= 0) {
          currentStage = idx;
          renderLifecycle();
          document.getElementById('lifecycle').scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      });
    });

    function renderFrustrationRouter() {
      const pills = document.getElementById('cat-pills');
      pills.innerHTML = GUIDE.friction_routing.map((row, idx) => `
        <button class="cat-pill ${idx === currentCat ? 'active' : ''}" data-idx="${idx}" data-accent="${esc(row.accent)}" type="button">
          ${esc(row.category)}
        </button>
      `).join('');
      pills.querySelectorAll('.cat-pill').forEach((btn) => {
        btn.addEventListener('click', () => {
          currentCat = Number(btn.dataset.idx);
          renderFrustrationRouter();
        });
      });

      const r = GUIDE.friction_routing[currentCat];
      const box = document.getElementById('router-detail');
      box.innerHTML = `
        <div class="router-box">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:12px;">
            <span style="font-size:1.12rem;font-weight:760;">Category: <code style="font-family:var(--mono);color:var(--${esc(r.accent)});">${esc(r.category)}</code></span>
            <span class="stage-meta-pill ac-${esc(r.accent)}" style="margin:0;">scope: ${esc(r.scope)}</span>
          </div>
          <div class="kv"><span class="kv-k">Covers</span><span class="kv-v">${esc(r.covers)}</span></div>
          <div class="kv"><span class="kv-k">Default Destination</span><span class="kv-v mono">${esc(r.destination)}</span></div>
          <div class="kv"><span class="kv-k">Briefing Injection</span><span class="kv-v">${esc(r.injection)}</span></div>
          <div class="kv"><span class="kv-k">Example Trigger</span><span class="kv-v" style="color:var(--text-1);">${esc(r.example)}</span></div>
        </div>
        <div class="router-box">
          <div style="font-family:var(--mono);font-size:0.74rem;color:var(--rose);margin-bottom:10px;">RECURRENCE &amp; AUTO-PROMOTION RULES</div>
          <ul class="bullet-list" style="margin-bottom:0;">
            <li><strong>No duplicate spam:</strong> similar frustrations in the same category reinforce the existing note (<code>recurrence += 1</code>, <code>pinned = true</code>).</li>
            <li><strong>Cross-project promotion:</strong> when a project-level friction repeats across <strong>${GUIDE.constants.friction_promote_projects_threshold}+ repos</strong>, it automatically moves to <code>profile/frictions/</code>.</li>
            <li><strong>Stack-aware precision:</strong> <code>tech/&lt;stack&gt;/</code> rules only inject when the active project's <code>overview.md</code> uses that stack.</li>
          </ul>
        </div>
      `;
    }

    function renderLayers() {
      const grid = document.getElementById('layers-grid');
      grid.innerHTML = GUIDE.layers.map((l) => `
        <div class="layer-card" style="border-color:color-mix(in srgb, var(--${esc(l.accent)}) 35%, rgba(255,255,255,0.08));">
          <div class="layer-top">
            <div>
              <div style="font-family:var(--mono);font-size:0.7rem;font-weight:700;color:var(--${esc(l.accent)});">${esc(l.layer)} · ${esc(l.name)}</div>
              <div class="layer-path">${esc(l.path)}</div>
            </div>
            <span class="layer-ttl">${esc(l.ttl)}</span>
          </div>
          <p>${esc(l.purpose)}</p>
          <div class="chips">${l.example_files.map((f) => `<span class="chip">${esc(f)}</span>`).join('')}</div>
        </div>
      `).join('');
    }

    function renderSim() {
      const threshold = GUIDE.constants.promote_hits_threshold;
      const promoted = simHits >= threshold;
      const pct = Math.min(100, Math.round((simHits / threshold) * 100));
      document.getElementById('sim-bar').style.width = pct + '%';
      document.getElementById('sim-title').textContent = promoted
        ? 'long/gotchas/fastapi-cors-gotcha.md  (Promoted on consolidate!)'
        : 'short/2026-12-20-fastapi-cors-gotcha.md';
      document.getElementById('sim-status').textContent = promoted
        ? `Hits: ${simHits} / ${threshold} · Ready for permanent promotion to long/ (no expiration)`
        : `Hits: ${simHits} / ${threshold} · TTL remaining: ${simTtl} days · Tier: short/`;
    }

    document.getElementById('sim-hit').addEventListener('click', () => {
      simHits += 1;
      simTtl += GUIDE.constants.reinforce_extend_days;
      renderSim();
    });
    document.getElementById('sim-reset').addEventListener('click', () => {
      simHits = 1;
      simTtl = GUIDE.constants.default_ttl_days;
      renderSim();
    });

    function renderCommands() {
      const grid = document.getElementById('cmd-grid');
      grid.innerHTML = GUIDE.commands.map((c, idx) => `
        <div class="cmd-card">
          <div class="cmd-top">
            <code class="cmd-code">$ ${esc(c.cmd)}</code>
            <button class="copy-btn" data-copy="${idx}" type="button">Copy</button>
          </div>
          <div class="cmd-desc">${esc(c.desc)}</div>
        </div>
      `).join('');
      grid.querySelectorAll('.copy-btn').forEach((btn) => {
        btn.addEventListener('click', async () => {
          const text = GUIDE.commands[Number(btn.dataset.copy)].cmd;
          try {
            await navigator.clipboard.writeText(text);
            btn.textContent = 'Copied';
            setTimeout(() => { btn.textContent = 'Copy'; }, 1200);
          } catch (_) {
            btn.textContent = 'Select';
          }
        });
      });
    }

    renderLifecycle();
    renderFrustrationRouter();
    renderLayers();
    renderSim();
    renderCommands();
  </script>
</body>
</html>
"""
