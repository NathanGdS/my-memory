# Conflict Resolution & Memory Lifecycle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable zero-LLM conflict resolution and note lifecycle management (`memory_forget`, active `supersedes`, `possible_conflicts`, and opposite-polarity friction protection) in `my-memory`.

**Architecture:** Introduce a dedicated `src/my_memory/lifecycle.py` module encapsulating note target resolution, archiving/purging (`forget_note`), polarity classification (`has_opposite_polarity`), and active conflict discovery (`find_possible_conflicts`). Extend `models.py` and `index.py` with backward-compatible revocation/superseding metadata, wire polarity protection into `frictions.py`, surface guardrail paths and filter inactive notes in `briefing.py`/`profile_sync.py`/`consolidate.py`, and expose the 8th MCP tool (`memory_forget`) plus CLI `forget` and active `--supersedes`.

**Tech Stack:** Python 3.11+, SQLite FTS5 (WAL), PyYAML, MCP stdio (`mcp`), pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-22-conflict-resolution-lifecycle-design.md`

## Global Constraints

- Zero LLM calls or external embedding dependencies inside `my-memory`.
- Backward-compatible YAML frontmatter (`status="active"` omitted when active; existing notes parse cleanly).
- Automatic SQLite schema migration on connect via `_MIGRATION_COLUMNS` (never break existing `.index/memory.sqlite`).
- Default revocation archives notes (`tier="archive"`, `pinned=False`); permanent deletion requires explicit `purge=True` / `--purge`.
- `possible_conflicts` is strictly advisory; never auto-archive or auto-delete without explicit `supersedes` or `memory_forget`.
- Strict TDD (Red-Green-Refactor) and full `pytest` verification before completion.

## Review Focus

1. **Invalid `supersedes` target on `memory_save` / `my-memory add`:** Must fail *before* creating the new note so no orphan `.md` file is left behind in the vault (pinned in Task 4).
2. **Negated permission phrasing (e.g., `"do not allow launching Studio"` vs `"never launch Studio"`):** Negation wrapping a permission word must classify as `"prohibit"`, not `"allow"`, so two prohibitions are NOT falsely flagged as opposite polarity (pinned in Task 2).
3. **Path traversal or protected catalog target in `forget_note`:** Targets like `../secret.md`, `index.md`, `log.md`, or `projects/app/handoff.md` must be rejected cleanly with `ValueError` without touching disk (pinned in Task 2).
4. **Already-archived note passed to `forget_note(purge=False)` vs `purge=True`:** Archiving an already-revoked/superseded note must raise `ValueError`, whereas `purge=True` must delete it permanently from disk and SQLite (pinned in Task 2).
5. **Existing legacy SQLite DB missing new columns (`status`, `superseded_by`, `revoked_reason`, `revoked_at`):** Opening an older SQLite index must auto-migrate and filter active notes cleanly without raising `OperationalError` (pinned in Task 1).

---

### Task 1: Model Metadata, Root Archive Location & SQLite Migration

**Files:**
- Modify: `src/my_memory/models.py`
- Modify: `src/my_memory/index.py`
- Modify: `src/my_memory/consolidate.py`
- Create: `tests/test_lifecycle.py`

**Interfaces:**
- Produces:
  - `Note.status: str = "active"`, `Note.superseded_by: str | None = None`, `Note.revoked_reason: str | None = None`, `Note.revoked_at: str | None = None`
  - `infer_location_metadata("archive/foo.md") -> ("archive", None)`
  - SQLite `notes` columns `status`, `superseded_by`, `revoked_reason`, `revoked_at` with automatic migration and active-only default search filtering.

- [ ] **Step 1: Write failing tests in `tests/test_lifecycle.py`** for `Note` status/revocation round-trip, root `archive/` inference, legacy SQLite migration, and `search_notes` excluding `status != 'active'` notes when `include_archive=False`.
- [ ] **Step 2: Run `uv run pytest tests/test_lifecycle.py -v`** and verify RED.
- [ ] **Step 3: Implement minimal changes in `models.py`, `index.py`, and `consolidate.py`**.
- [ ] **Step 4: Run `uv run pytest tests/test_lifecycle.py -v`** and verify GREEN.

---

### Task 2: Core Lifecycle Module (`lifecycle.py`) — Forget, Polarity & Conflict Discovery

**Files:**
- Create: `src/my_memory/lifecycle.py`
- Modify: `tests/test_lifecycle.py`

**Interfaces:**
- Consumes: `Note`, `parse_markdown_note`, `_safe_resolve_inside`, `list_note_files`, `is_placeholder_profile_note`, `delete_note`, `upsert_note`, `append_log_entries`.
- Produces:
  - `ForgetResult(action, old_path, new_path, status, title, reason, purged)`
  - `ConflictCandidate(path, title, tier, kind, excerpt, opposite_polarity)`
  - `resolve_note_target(vault_dir: Path, target: str, *, include_archive: bool = False) -> Path`
  - `forget_note(vault_dir: Path, target: str, *, reason: str = "", purge: bool = False, status: str = "revoked", superseded_by: str | None = None, today: dt.date | None = None) -> ForgetResult`
  - `has_opposite_polarity(text_a: str, text_b: str) -> bool`
  - `find_possible_conflicts(vault_dir: Path, *, title: str, body: str, project: str | None = None, exclude_paths: Sequence[str] = (), limit: int = 3) -> list[ConflictCandidate]`

- [ ] **Step 1: Write failing tests in `tests/test_lifecycle.py`** covering:
  - Archiving project note, profile note, profile friction, tech friction;
  - Purging active and archived notes (`purge=True`);
  - Target resolution by path and `id`, ambiguous `id`, missing target, path traversal, protected catalog/handoff files, double-archive error;
  - Polarity detection (prohibition vs permission, negated permission `"do not allow"` -> prohibit, neutral text);
  - `find_possible_conflicts` (overlap + `opposite_polarity=True`, skips archive/overview/recent-activity/self).
- [ ] **Step 2: Run `uv run pytest tests/test_lifecycle.py -v`** and verify RED.
- [ ] **Step 3: Implement `src/my_memory/lifecycle.py`**.
- [ ] **Step 4: Run `uv run pytest tests/test_lifecycle.py -v`** and verify GREEN.

---

### Task 3: Frictions Polarity Protection, Briefing Paths, Profile Sync & Hook Triggers

**Files:**
- Modify: `src/my_memory/frictions.py`
- Modify: `src/my_memory/briefing.py`
- Modify: `src/my_memory/profile_sync.py`
- Modify: `src/my_memory/hooks.py`
- Modify: `tests/test_lifecycle.py`
- Modify: `tests/test_frictions.py`

**Interfaces:**
- Consumes: `has_opposite_polarity`, `find_possible_conflicts`, `resolve_note_target`, `forget_note`, `ConflictCandidate`.
- Produces:
  - `FrictionResult.possible_conflicts: list[ConflictCandidate]` and `FrictionResult.superseded_path: str | None`
  - `record_friction(..., supersedes: str | None = None)`
  - `build_briefing` skips inactive/archived notes and includes `(<path>)` in `## Guardrails` bullets.
  - `render_profile_block` skips inactive/archived notes and includes conflict/revocation trigger guidance.

- [ ] **Step 1: Write failing tests** for opposite-polarity friction non-reinforcement + `possible_conflicts`, `record_friction(..., supersedes=...)`, `build_briefing` guardrail paths + revoked filtering, and `render_profile_block` filtering.
- [ ] **Step 2: Run targeted pytest** and verify RED.
- [ ] **Step 3: Update `frictions.py`, `briefing.py`, `profile_sync.py`, and `hooks.py`**.
- [ ] **Step 4: Run targeted pytest** and verify GREEN.

---

### Task 4: MCP Tools, CLI Commands, Docs & Version Bump (`v0.8.0`)

**Files:**
- Modify: `src/my_memory/mcp_server.py`
- Modify: `src/my_memory/cli.py`
- Modify: `src/my_memory/__init__.py`
- Modify: `pyproject.toml`
- Modify: `README.md`
- Modify: `tests/test_agents_and_mcp.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_lifecycle.py`

**Interfaces:**
- Produces:
  - MCP tool `memory_forget(path: str, reason: str = "", purge: bool = False) -> str`
  - Updated MCP `memory_save(..., supersedes: str | None = None) -> str` (pre-validates `supersedes`, archives old note, returns `superseded_note` and `possible_conflicts`)
  - Updated MCP `memory_record_friction(..., supersedes: str | None = None) -> str`
  - CLI `my-memory forget <target> [--reason ...] [--purge]`
  - CLI `my-memory add --supersedes <target>` (pre-validates and archives old note)

- [ ] **Step 1: Write failing tests** in `tests/test_lifecycle.py`, `tests/test_agents_and_mcp.py`, and `tests/test_cli.py` for MCP `memory_forget`, MCP `memory_save(supersedes=...)` (valid + invalid pre-validation with no orphan), `possible_conflicts` via MCP, and CLI `forget` + `add --supersedes`.
- [ ] **Step 2: Run targeted pytest** and verify RED.
- [ ] **Step 3: Implement MCP server and CLI changes, bump version to `0.8.0`, and update `README.md`**.
- [ ] **Step 4: Run full `uv run pytest -v`** and verify 100% GREEN.
- [ ] **Step 5: Commit changes and refresh installed global `my-memory` CLI if applicable.**
