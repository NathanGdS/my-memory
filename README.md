# my-memory

Lightweight, portable, zero-LLM local memory for AI coding agents — backed by **Markdown + Git** as the single source of truth and **SQLite FTS5 (WAL)** as a disposable, rebuildable search index.

Built to share persistent memory seamlessly across **Claude Code**, **Codex**, and **Antigravity** over a single `stdio` MCP server, with zero background daemons and zero API keys required.

---

## Why `my-memory`?

- **Markdown + Git as Source of Truth:** Every note is a plain `.md` file with YAML frontmatter inside `~/my-memory/` (or `$MY_MEMORY_DIR`). Open it in Obsidian, edit it by hand, `grep` it, or inspect full history with `git log`.
- **Disposable SQLite FTS5 Index:** Fast BM25 full-text search (`unicode61` with diacritic removal) stored in `.index/memory.sqlite`. Delete it anytime — `my-memory reindex` rebuilds it from Markdown in under a second.
- **Short-Term TTL + Usage Reinforcement:** Transient session notes start in `short/` with a TTL (default `7d`). Every time a note is matched in search or read, `hits` increments by `1` and its expiration window extends (`+7d`).
- **Automatic Consolidation ("Sleep" Pass):** `my-memory consolidate` promotes frequently accessed notes (`hits >= 3`, decisions, or rules) to permanent `long/` memory (or `#profile` notes to global `profile/`), moves expired notes to `archive/` (reversible, excluded from default search), refreshes `index.md`, appends to `log.md`, and creates a Git commit.
- **Structured Frustration Learning & Guardrails:** Automatically diagnoses user frustrations (`what_happened`, `root_cause`, `prevention`) across 9 origin categories (`planning`, `execution`, `autonomy`, `workflow`, `tooling`, `tech`, `communication`, `design`, `other`), routes rules by category (`profile/frictions/`, stack-scoped `tech/<stack>/`, or `projects/<proj>/long/frictions/`), tracks recurrence without duplicating notes, promotes cross-project recurrences (2+ repos) to global `profile/`, and injects high-priority `## Guardrails` into `SessionStart` briefings.
- **Multi-Agent Safe:** Uses SQLite `WAL` mode (`busy_timeout=5000`) and a `stdio` MCP server (`my-memory mcp`) so multiple agents running concurrently never lock each other out, plus `handoff.md` for explicit agent-to-agent baton passing.
- **Strictly Separated Code & Data:** This repository contains only the CLI/MCP tool. Your personal vault lives in `~/my-memory/` and can be synced privately across machines with `my-memory sync`.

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
# 1. Create ~/my-memory/, install MCP + lifecycle hooks + global triggers, AND bootstrap existing sessions
my-memory init --setup-agents --bootstrap

# (Optional) Preview what bootstrap would import first without writing files:
my-memory bootstrap --dry-run

# (Optional) Force-configure all 3 supported agents (Claude Code, Codex, Antigravity):
my-memory init --setup-agents --agents all
```

### Automatic Memory Triggers & Lifecycle Hooks

Running `my-memory init --setup-agents` configures **3 automatic triggers** across **Claude Code**, **Codex**, and **Antigravity** so memory stays active without manual babysitting:

1. **Immediate Intent, Correction & Frustration Capture (MCP + Global Rules):**
   - Injects imperative trigger instructions in the MCP server and global agent rule files (`~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`), instructing agents to persist memory notes and guardrails in **concise English** to save tokens.
   - Detecting frustration, impatience, rejected output, omissions, or repeated corrections triggers an **immediate** `memory_record_friction` call (after fixing the immediate issue), recording structured diagnosis + prevention rule with a discreet 1-line notice.
   - Saying *"always do X"*, *"never do Y"*, *"remember that..."*, or correcting the agent triggers an **immediate** `memory_save` call (`tier="profile"` for personal/cross-project habits; `tier="long"` for repo-specific rules/decisions; `tier="short"` for newly solved bug gotchas) — writing to `my-memory` so all 3 agents share the rule immediately.
2. **Automatic `SessionStart` Briefing Hook:**
   - Registers a lightweight `SessionStart` hook (`~/.claude/settings.json`, `~/.codex/hooks.json`, and `~/.gemini/config/hooks.json`) that detects your active project (even inside `.claude/worktrees/...`), auto-generates `overview.md`, and injects `memory_briefing(project)` (including stack-matched `## Guardrails`) automatically on turn 1.
3. **Debounced `SessionEnd` / `Stop` Auto-Consolidation Hook:**
   - Captures rolling Git activity (`short/recent-activity.md`), promotes hot `short/` notes (`hits >= 3`, decisions, rules) to `long/` or `profile/`, archives expired notes, refreshes `index.md`, and commits to your local vault when needed (`<5ms` check when clean).

### Structured Frustration Learning & Guardrails (`memory_record_friction`)

When an agent frustrates you, `my-memory` captures the root cause and turns it into a permanent guardrail so no agent repeats the mistake:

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

- **Recurrence & Auto-Promotion:** Similar frustrations in the same category reinforce the existing note (`recurrence += 1`, `pinned = True`, appends to `## Occurrences`) instead of creating duplicates. If a project-level friction repeats across **2+ projects**, it automatically promotes to `profile/frictions/` so it applies everywhere.
- **Stack-Aware Briefing Injection:** `## Guardrails (Learned from Frustrations)` is injected at the top of `SessionStart` briefings (global + matching `tech/` stack detected from `overview.md` + active project), ordered by recurrence.

### Zero-Cold-Start Bootstrap (`my-memory bootstrap`)

Instead of starting from an empty vault, `my-memory bootstrap` scans your installed agents (**Claude Code**, **Codex**, and **Antigravity**) locally and populates your vault in seconds — **100% offline, zero LLM calls, with automatic secret redaction**:

1. **Global Rules → `profile/`:** Imports `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` (automatically stripping managed `my-memory` blocks to avoid self-import loops).
2. **Curated Agent Memories → `long/` (and `profile/`):** Imports curated per-project memories from `~/.claude/projects/*/memory/*.md`, `~/.codex/memories_*.sqlite`, and Antigravity Knowledge Items (`~/.gemini/antigravity/knowledge/`).
3. **Recent Sessions (default: last 14 days) → `short/`:** Extracts a clean, consolidated activity digest per active project across Claude Code, Codex, and Antigravity (`conversation_summaries.db` + `brain/` transcripts) with a `14d` TTL — merging git worktrees into their parent project, filtering out scratch/subagent noise, and redacting API keys, tokens, and credentials (`sk-...`, `ghp_...`, `Bearer ...`, `*_SECRET=...`, PEM keys).
4. **Automatic Consolidation:** Builds `index.md`, logs the import in `log.md`, indexes everything into SQLite FTS5, and commits locally. Running `my-memory bootstrap` multiple times is idempotent.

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
├── tech/                        # Stack-scoped guardrails (injected only when project stack matches)
│   └── <stack>/
│       └── <slug>.md
├── projects/
│   └── my-app/
│       ├── handoff.md           # Agent-to-agent session handoff (open | claimed)
│       ├── short/               # Short-term project memory (TTL: 7–14 days, reinforced on use)
│       │   ├── recent-activity.md
│       │   └── 2026-12-17-fastapi-cors-bug.md
│       ├── long/                # Consolidated long-term project memory (no expiration)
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
| `memory_save(title, body, project, tier, kind, tags, ttl_days, pinned)` | Write a new `.md` note (`short`, `long`, `tech`, or `profile`) and index it immediately. |
| `memory_record_friction(title, category, what_happened, root_cause, prevention, scope, project, stack, tags)` | Record a structured frustration in concise English; routes by category, reinforces recurrences, and promotes cross-project frictions to global `profile/`. |
| `memory_read(path)` | Read a full note by vault-relative path and reinforce its retention (`hits += 1`, `+7d`). |
| `memory_handoff(project, action, summary, next_steps, from_agent)` | `read`, `write`, or `claim` a project's `handoff.md` when switching agents. |
| `memory_consolidate(project, dry_run=False)` | Promote hot notes to `long/` or `profile/`, archive expired notes, refresh `index.md`, and `git commit`. |

---

## CLI Reference

```bash
# Initialize vault, configure MCP clients, and bootstrap from recent local agent sessions
my-memory init [--setup-agents] [--agents claude,codex,antigravity|all] [--bootstrap] [--days 14]

# Run (or preview) cold-start bootstrap at any time
my-memory bootstrap [--days 14] [--dry-run] [--overwrite]

# Add a note (use --body - to pipe Markdown from stdin)
my-memory add "FastAPI CORS Gotcha" \
  --project my-app \
  --tier short \
  --kind gotcha \
  --tags fastapi,cors \
  --ttl 7d \
  --body "Explicitly list origins when allow_credentials=True."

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
