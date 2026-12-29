# my-memory

[![M8ven Score](https://m8ven.ai/badge/mcp/nathangds-my-memory-jsqshq?v=cac334337f73c194bba86cc068fb33fd)](https://m8ven.ai/mcp/nathangds-my-memory-jsqshq?s=readme)

Lightweight, portable, zero-LLM local memory for AI coding agents — backed by **Markdown + Git** as the single source of truth and **SQLite FTS5 (WAL)** as a disposable, rebuildable search index.

Built to share persistent memory seamlessly across **Claude Code**, **Codex**, and **Antigravity** over a single `stdio` MCP server, with zero background daemons and zero API keys required.

---

## How It Works

![How my-memory works](docs/assets/how-it-works.svg)

> Prefer exploring interactively? Run **`my-memory how-it-works`** to open the visual walkthrough in your browser, or **`my-memory how-it-works --text`** to print the ASCII architecture and lifecycle directly in your terminal.

### A Day in the Life of a Memory

Instead of stuffing entire transcripts into vector databases or relying on cloud LLM summarization, `my-memory` runs a deterministic **5-stage loop** directly on top of plain Markdown files in `~/my-memory/`:

1. **Wake Up (`SessionStart` Hook) — Turn-1 Context Without Copy-Paste**
   The moment you start a session in Claude Code, Codex, or Antigravity, a lightweight hook detects your active repo (even inside `.claude/worktrees/...`), auto-generates or refreshes `overview.md`, and injects a token-budgeted briefing: priority `## Guardrails` (global + stack-matched `tech/<stack>/` + project), any open `handoff.md`, recent Git commits, and your `profile/` rules.

2. **Work & Reinforce (Live MCP) — Useful Knowledge Strengthens Automatically**
   As you work, agents query `.index/memory.sqlite` with BM25 (`memory_search`) and save standing preferences or bug gotchas (`memory_save`). New working notes start in `short/` with a `7d` TTL — every time a note is matched or read, `hits` increments by `1` and its expiration extends `+7d`. Noise fades; useful knowledge survives.

3. **Turn Frustrations into Guardrails (`memory_record_friction`) — Never Repeat a Correction**
   When an agent annoys you, skips verification, ignores your visual taste, or acts without asking, it fixes the issue first and records a structured diagnosis (`what_happened`, `root_cause`, `prevention`) across **9 categories**. Similar frustrations reinforce the same note (`recurrence += 1`, `pinned = true`) instead of creating duplicates, and project frictions seen across **2+ repos** automatically promote to global `profile/frictions/`.

4. **Sleep Consolidation (`SessionEnd` / `Stop` Hook) — Promote Hot, Archive Cold**
   When a session finishes, a debounced consolidation pass (`<5ms` when clean) captures recent Git activity (`short/recent-activity.md`), promotes proven `short/` notes (`hits >= 3`, decisions, rules, or `#profile` tags) into permanent `long/` or `profile/`, moves expired notes into reversible `archive/`, refreshes `index.md`, appends to `log.md`, and creates a local Git commit.

5. **Pass the Baton & Sync (`handoff` + `sync`) — Switch Agents or Machines Effortlessly**
   Because every agent shares the same Markdown vault and SQLite `WAL` index (`busy_timeout=5000ms`), Claude Code can write a `handoff.md` (`status: open`) that Codex or Antigravity claims on turn 1. Run `my-memory sync` anytime to sync your private vault across machines via Git.

### Core Design Principles

- **Markdown + Git as Single Source of Truth:** Every memory is a readable `.md` file with YAML frontmatter in `~/my-memory/` (or `$MY_MEMORY_DIR`). Edit it in Obsidian, `grep` it, or audit history with `git log`.
- **Disposable SQLite FTS5 Index:** Fast BM25 search (`unicode61` with diacritic removal) lives in gitignored `.index/memory.sqlite`. Delete it anytime — `my-memory reindex` rebuilds it from Markdown in under a second.
- **Zero LLMs, Zero Daemons, 100% Local:** No API keys, no background services, no vendor lock-in.
- **Strictly Separated Code & Data:** This repo contains only the CLI and MCP server. Your personal vault lives outside in `~/my-memory/`.

---

## Installation

Requires **Python 3.11+**.

```bash
# Recommended: install globally via uv
uv tool install git+https://github.com/NathanGdS/my-memory

# Or via pipx
pipx install git+https://github.com/NathanGdS/my-memory
```

For local development from a clone:

```bash
git clone https://github.com/NathanGdS/my-memory.git
cd my-memory
uv venv
uv pip install -e ".[dev]"
```

---

## Quickstart

```bash
# 1. Create ~/my-memory/, wire MCP + lifecycle hooks + triggers, AND bootstrap existing sessions
my-memory init --setup-agents --bootstrap

# (Optional) Preview what bootstrap would import first without writing files:
my-memory bootstrap --dry-run

# (Optional) Force-configure all 3 supported agents (Claude Code, Codex, Antigravity):
my-memory init --setup-agents --agents all

# (Optional) Open the interactive visual walkthrough anytime:
my-memory how-it-works
```

### What `init --setup-agents` Configures

1. **Immediate Capture Rules (MCP + Global Instructions):** Injects trigger guidance into the MCP server and global agent files (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`) so standing preferences (`memory_save`), bug gotchas, and user frustrations (`memory_record_friction`) are captured immediately in concise English and shared across all 3 agents.
2. **Lifecycle Hooks (`SessionStart` + `SessionEnd`):** Registers automatic briefing injection and debounced sleep consolidation in `~/.claude/settings.json`, `~/.codex/hooks.json`, and `~/.gemini/config/hooks.json`.

### Zero-Cold-Start Bootstrap (`my-memory bootstrap`)

Instead of starting from an empty vault, `my-memory bootstrap` scans your locally installed agents (**Claude Code**, **Codex**, and **Antigravity**) **100% offline with automatic secret redaction**:

1. **Global Rules → `profile/`:** Imports `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` (stripping managed `my-memory` blocks to avoid loops).
2. **Curated Agent Memories → `long/` (and `profile/`):** Imports per-project memories from `~/.claude/projects/*/memory/*.md`, `~/.codex/memories_*.sqlite`, and Antigravity Knowledge Items (`~/.gemini/antigravity/knowledge/`).
3. **Recent Sessions (default: last 14 days) → `short/`:** Builds a clean per-project digest across all 3 agents with a `14d` TTL — merging git worktrees into their parent repo, filtering noise, and redacting tokens/secrets (`sk-...`, `ghp_...`, `Bearer ...`, `*_SECRET=...`, PEM keys).
4. **Idempotent Consolidation:** Refreshes `index.md`, logs to `log.md`, indexes into SQLite FTS5, and commits locally.

### Structured Frustration Routing (`memory_record_friction`)

| Category | Covers | Default Routing (`scope="auto"`) |
| :--- | :--- | :--- |
| `autonomy` | Acting without asking (paid APIs/models, auto-commit, opening apps) | Global (`profile/frictions/`) |
| `communication` | Response style, tone, verbosity, formatting habits | Global (`profile/frictions/`) |
| `tooling` | Local tools & OS environment (Chrome, Docker, CLI paths) | Global (`profile/frictions/`) |
| `tech` | Language, framework, engine, or library quirks | Stack-scoped (`tech/<stack>/`, injected only in matching projects) |
| `planning` | Scoping, skipping steps, scope creep, assumptions | Project (`projects/<proj>/long/frictions/`) |
| `execution` | Omissions, skipping tests/verification, regressions | Project (`projects/<proj>/long/frictions/`) |
| `workflow` | Git conventions, PR sizing, spec/ADR locations | Project (`projects/<proj>/long/frictions/`) |
| `design` | Visual taste, dark/light theme, UI/UX polish | Project (`projects/<proj>/long/frictions/`) |
| `other` | Any other origin | Project (`projects/<proj>/long/frictions/`) |

---

## Vault Structure

Your personal data lives in `~/my-memory/` by default (override anytime via `$MY_MEMORY_DIR` or `--vault <path>`):

```text
~/my-memory/
├── index.md                     # Live catalog (Karpathy LLM-Wiki style)
├── log.md                       # Append-only chronological activity log
├── profile/                     # Layer 0: Global preferences (cross-project, never expires)
│   ├── frictions/               # Global guardrails (autonomy, communication, tooling, promoted)
│   ├── workflow.md
│   ├── stack.md
│   └── communication.md
├── tech/                        # Layer 1: Stack-scoped guardrails (injected only on stack match)
│   └── <stack>/
│       └── <slug>.md
├── projects/
│   └── my-app/
│       ├── handoff.md           # Agent-to-agent session handoff (open | claimed)
│       ├── short/               # Layer 3: Short-term memory (TTL: 7–14 days, reinforced on use)
│       │   ├── recent-activity.md
│       │   └── 2026-12-17-fastapi-cors-bug.md
│       ├── long/                # Layer 2: Consolidated long-term memory (permanent)
│       │   ├── overview.md
│       │   ├── decisions/
│       │   ├── gotchas/
│       │   └── frictions/       # Project-specific guardrails (auto-promoted if seen in 2+ repos)
│       └── archive/             # Expired short-term notes (kept in Git, hidden from default search)
└── .index/
    └── memory.sqlite            # Derived FTS5 + WAL index (gitignored, disposable)
```

### Note Format

```markdown
---
id: 2026-12-17-fastapi-cors-bug
tier: short
kind: gotcha
project: my-app
tags:
- fastapi
- cors
created_at: '2026-12-17'
last_accessed: '2026-12-17'
expires_at: '2026-12-24'
hits: 1
pinned: false
supersedes: null
---

# FastAPI CORS Error on Localhost

When `allow_credentials=True` is enabled, `allow_origins=["*"]` is rejected by browsers.
List `http://localhost:5173` explicitly.
```

Notes edited manually in Obsidian (even without YAML frontmatter) are parsed and indexed gracefully.

---

## MCP Server (`my-memory mcp`)

`my-memory init --setup-agents` writes portable, zero-hardcoded-path configurations for your coding agents:

- **Claude Code (`~/.claude.json`):**
  ```json
  {
    "mcpServers": {
      "my-memory": { "command": "my-memory", "args": ["mcp"] }
    }
  }
  ```
- **Codex (`~/.codex/config.toml`):**
  ```toml
  [mcp_servers.my-memory]
  command = "my-memory"
  args = ["mcp"]
  ```
- **Antigravity (`~/.gemini/config/mcp_config.json`):**
  ```json
  {
    "mcpServers": {
      "my-memory": { "command": "my-memory", "args": ["mcp"] }
    }
  }
  ```

### Exposed MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `memory_briefing(project, max_chars=3500)` | Compact session-start context: `overview.md` + open `handoff.md` + priority `## Guardrails` + recent Git activity + global `profile/` + project note map. |
| `memory_search(query, project, include_archive=False, limit=5)` | BM25 full-text search across notes (including `profile/` and `tech/`); automatically increments `hits` and extends `expires_at` (`+7d`). |
| `memory_save(title, body, project, tier, kind, tags, ttl_days, pinned, supersedes)` | Write a new `.md` note (`short`, `long`, `tech`, or `profile`) and index it immediately. Pass `supersedes` to archive an obsolete conflicting rule atomically; returns advisory `possible_conflicts`. |
| `memory_record_friction(title, category, what_happened, root_cause, prevention, scope, project, stack, tags, supersedes)` | Record a structured frustration in concise English; routes by category, reinforces same-polarity recurrences without reinforcing opposite-polarity rules, promotes cross-project frictions, and returns `possible_conflicts`. |
| `memory_forget(path, reason, purge=False)` | Revoke and archive an obsolete note or guardrail by path or note ID (hiding it from briefing and default search). Pass `purge=True` to permanently delete the `.md` file from disk. |
| `memory_read(path)` | Read a full note by vault-relative path and reinforce its retention (`hits += 1`, `+7d`). |
| `memory_handoff(project, action, summary, next_steps, from_agent)` | `read`, `write`, or `claim` a project's `handoff.md` when switching agents. |
| `memory_consolidate(project, dry_run=False)` | Promote hot notes to `long/` or `profile/`, archive expired notes, refresh `index.md`, and `git commit`. |

---

## CLI Reference

```bash
# Open the interactive visual "How It Works" guide in your browser (or print ASCII in terminal)
my-memory how-it-works [--text] [--output ./how-it-works.html] [--no-open]

# Initialize vault, configure MCP clients, and bootstrap from recent local agent sessions
my-memory init [--setup-agents] [--agents claude,codex,antigravity|all] [--bootstrap] [--days 14]

# Run (or preview) cold-start bootstrap at any time
my-memory bootstrap [--days 14] [--dry-run] [--overwrite]

# Add a note (pass --supersedes <old-path-or-id> to archive a replaced rule; --body - reads stdin)
my-memory add "FastAPI CORS Gotcha" \
  --project my-app \
  --tier short \
  --kind gotcha \
  --tags fastapi,cors \
  --ttl 7d \
  --body "Explicitly list origins when allow_credentials=True."

# Revoke and archive an obsolete rule or guardrail (add --purge to delete permanently)
my-memory forget profile/frictions/old-guardrail.md --reason "User authorized this action" [--purge]

# Full-text BM25 search (reinforces matched notes unless --no-reinforce is passed)
my-memory search "allow_credentials" --project my-app

# Record or inspect structured user frustrations & guardrails
my-memory friction add "Never add Co-Authored-By to commits" \
  --category workflow \
  --project my-app \
  --what "Agent added Co-Authored-By trailer to git commit." \
  --cause "Default commit template included co-author trailer." \
  --prevention "Never add Co-Authored-By trailers to git commit messages."
my-memory friction list [--category workflow] [--project my-app] [--tier profile|tech|long]

# Read a note by vault-relative path
my-memory read projects/my-app/short/2026-12-17-fastapi-cors-gotcha.md

# Print compact session-start briefing
my-memory briefing --project my-app

# Write or claim an agent handoff
my-memory handoff my-app --action write --from-agent claude \
  --summary "Auth endpoints implemented" \
  --next-steps "Add integration tests for token refresh"
my-memory handoff my-app --action claim --from-agent codex

# Consolidate short-term memory (use --dry-run to preview)
my-memory consolidate [--project my-app] [--dry-run]

# Sync global profile/ preferences into agent instruction files
my-memory profile apply [--target ~/.claude/CLAUDE.md] [--all-agents]

# Lifecycle hook handlers (invoked automatically by Claude Code, Codex, and Antigravity)
my-memory hook session-start --agent <claude|codex|antigravity>
my-memory hook session-end --agent <claude|codex|antigravity>

# Rebuild the SQLite FTS5 index from Markdown
my-memory reindex

# Open the interactive HTML Telemetry Dashboard (with live 1-click "Sync Now" button)
my-memory dashboard [--static] [--output ./dashboard.html] [--sync-first]

# Sync your vault across computers via a private Git remote
my-memory sync
```

Every command supports `--vault <path>` and `--json` for scripting.

---

## Interactive Telemetry Dashboard (`my-memory dashboard`)

Inspect the live state and sync freshness of your memory vault in your browser:

```bash
# Launch local 127.0.0.1 telemetry view with 1-click "Sync Now" button
my-memory dashboard

# Or generate a standalone offline HTML snapshot and exit immediately
my-memory dashboard --static
```

Shows total notes by tier (`profile`, `tech`, `long`, `short`, `archive`) and kind, **Frustrations & Guardrails** (by category, scope, and recurrence), **exact last-synced timestamps and drift detection** across SQLite FTS5, Git, and each agent (**Claude Code**, **Codex**, **Antigravity** — MCP, hooks, and global rules), short-term promotion progress (`hits` toward `3`), TTL countdowns, per-project activity, open handoffs, `log.md` timeline, and an instant client-side Note Explorer.

---

## Cross-Machine Sync

To keep your personal memory synchronized across multiple computers (e.g., desktop and laptop), point `~/my-memory/` at your own **private** Git repository:

```bash
git -C ~/my-memory remote add origin git@github.com:<you>/my-private-vault.git
my-memory sync   # auto-commits local edits -> git pull --rebase -> reindex FTS5 -> git push
```

---

## Running Tests

```bash
uv run pytest -v
```

---

## Inspiration

- [Andrej Karpathy — `llm-wiki.md`](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) (*Compile, not retrieve*) and [LLM Wiki v2](https://gist.github.com/rohitg00/2067ab416f7bbe447c1977edaaa681e2) (memory tiers, decay, supersession).
- [Fabio Akita — `akitaonrails/ai-memory`](https://github.com/akitaonrails/ai-memory).
