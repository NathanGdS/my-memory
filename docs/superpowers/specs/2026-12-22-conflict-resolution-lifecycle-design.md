# Conflict Resolution & Memory Lifecycle Design (`v0.8.0`)

**Date:** 2026-12-22  
**Status:** Approved design — ready for spec review  
**Scope:** `my-memory` local memory engine (zero-LLM, Markdown + Git + SQLite FTS5)

## Problem Statement

Today, `my-memory` is effectively append-only through MCP:

1. `memory_save` always creates a new `.md` file via `_unique_note_path` and never supersedes or archives older conflicting notes.
2. There is no MCP tool (or CLI command) to revoke, archive, or purge an obsolete rule or guardrail.
3. The `supersedes` field exists in `Note` and SQLite, but is neither exposed on `memory_save` nor enforced during briefing/search.
4. `## Guardrails` in `briefing.py` does not include note paths, forcing an extra search before revoking a guardrail.
5. `frictions.py` ignores negation words (`not`, `nao`, `nunca`, `sem`) in `_STOPWORDS` and matches solely on Jaccard token overlap, which can mistakenly **reinforce** (`recurrence += 1`) an old prohibition when the user grants an opposite permission.

When a user changes their mind (e.g., previously *"never do X without asking"*, later *"I authorize you to do X"*), both instructions coexist and future sessions tend to obey the pinned guardrail at the top of the briefing instead of the newer instruction.

## Goals & Non-Goals

### Goals
- Keep `my-memory` **100% local and zero-LLM** (semantic judgment stays with the calling AI agent).
- Archive superseded/revoked notes by default (`tier="archive"`, auditable metadata + Git history), with an explicit `purge=True` (`--purge`) option for permanent disk deletion.
- Provide a single, composable MCP lifecycle tool (`memory_forget`) and activate `supersedes` on `memory_save`, `memory_record_friction`, and `my-memory add`.
- Return lightweight `possible_conflicts` hints from `memory_save` and `memory_record_friction` so the calling agent can resolve contradictions immediately.
- Prevent opposite-polarity instructions from reinforcing existing frictions in `frictions.py`.
- Expose note paths in `## Guardrails` so agents can revoke/supersede guardrails in a single tool call.

### Non-Goals
- No LLM calls or embeddings inside `my-memory`.
- No automatic/silent archiving or deletion of existing notes without explicit `supersedes` or `memory_forget`.
- No separate `memory_update` in-place mutation tool (superseding preserves clean chronological auditability).

---

## Architecture & Module Design

Introduce a focused module `src/my_memory/lifecycle.py` with single responsibility for note revocation, superseding, polarity detection, and conflict candidate discovery.

### 1. Data Model & Frontmatter (`src/my_memory/models.py`)

Add four optional, backward-compatible fields to `Note`:

- `status: str = "active"` — valid values: `"active"`, `"superseded"`, `"revoked"`. Omitted from serialized YAML when `"active"` to keep existing active notes untouched and clean.
- `superseded_by: str | None = None` — set on the archived old note, pointing to the new note's vault-relative POSIX path. Omitted from YAML when `None`.
- `revoked_reason: str | None = None` — optional concise reason for revocation/superseding. Omitted from YAML when `None`.
- `revoked_at: str | None = None` — ISO date (`YYYY-MM-DD`) when archived/revoked. Omitted from YAML when `None`.

Parsing rules:
- Existing notes without `status` default to `status="active"`.
- Invalid `status` values coerce to `"active"` (unless `tier == "archive"` with `superseded_by` or `revoked_at`, preserved cleanly).
- `infer_location_metadata(rel_posix)`: recognize root-level `archive/...` paths as `("archive", None)` alongside `projects/<proj>/archive/...` -> `("archive", proj)`.

### 2. SQLite FTS5 Index (`src/my_memory/index.py`)

- Add migration columns via `_MIGRATION_COLUMNS`:
  - `status TEXT DEFAULT 'active'`
  - `superseded_by TEXT`
  - `revoked_reason TEXT`
  - `revoked_at TEXT`
- Update `_SCHEMA_SQL` and `_upsert_note_conn` to store all four columns.
- Update `_run_fts_query`: when `tier` is not explicitly set and `include_archive=False`, filter:
  `n.tier != 'archive' AND COALESCE(n.status, 'active') = 'active'`.

### 3. Lifecycle Operations (`src/my_memory/lifecycle.py`)

#### Data Structures
- `ForgetResult(action, old_path, new_path, status, title, reason, purged)` where `action` is `"archived"` or `"purged"`.
- `ConflictCandidate(path, title, tier, kind, excerpt, opposite_polarity)`.

#### Target Resolution: `resolve_note_target(vault_dir, target) -> Path`
1. Reject empty target or vault-escaping paths (`_safe_resolve_inside`).
2. Reject root catalog/log files (`index.md`, `log.md`, `readme.md`) and `handoff.md`.
3. If `target` resolves directly to an existing `.md` file inside `vault_dir`, return it.
4. Otherwise, scan `list_note_files(vault_dir)` and match by `note.id == target` (or `fpath.stem == target`), preferring active notes (`tier != "archive"` and `status == "active"`) over archived ones; if 0 active matches exist and `purge=True`, allow matching archived notes by `id`.
5. If 0 matches -> raise `FileNotFoundError`. If >1 matches -> raise `ValueError` listing the ambiguous relative paths so the caller can pass an exact path.

#### Archiving / Purging: `forget_note(...) -> ForgetResult`
Signature:
```python
forget_note(
    vault_dir: Path,
    target: str,
    *,
    reason: str = "",
    purge: bool = False,
    status: str = "revoked",  # "revoked" | "superseded"
    superseded_by: str | None = None,
    today: dt.date | None = None,
) -> ForgetResult
```
Behavior:
- Resolve `target` via `resolve_note_target`.
- If `purge=True`:
  - Unlink the `.md` file from disk.
  - Delete its row from SQLite via `delete_note(vault_dir, rel_posix)`.
  - Append a `purge` entry to `log.md`.
  - Return `ForgetResult(action="purged", old_path=rel_posix, new_path=None, status="purged", ...)`.
- If `purge=False`:
  - If the note is already in `tier == "archive"` and `status in ("revoked", "superseded")`, raise `ValueError` (already archived; pass `purge=True` to delete permanently).
  - Compute archive destination:
    - If `note.project` (project-scoped note): `vault_dir / "projects" / note.project / "archive" / <unique_filename>`.
    - Otherwise (`profile/` or `tech/` global note): `vault_dir / "archive" / <unique_filename>`.
  - Update note metadata: `tier = "archive"`, `pinned = False`, `expires_at = None`, `status = status`, `superseded_by = superseded_by`, `revoked_reason = clean_reason or None`, `revoked_at = date_str`, `path = new_rel`.
  - Write archived note to destination, unlink original file.
  - Update SQLite: `delete_note(vault_dir, old_rel)` + `upsert_note(vault_dir, note)`.
  - Append `revoke` or `supersede` entry to `log.md`.
  - Return `ForgetResult(action="archived", old_path=old_rel, new_path=new_rel, ...)`.

#### Polarity Detection: `has_opposite_polarity(text_a, text_b) -> bool`
- Normalize ASCII lowercase tokens and bigrams (`do not`, `ok to`, `okay to`, `allowed to`, `permitted to`, `free to`).
- Prohibition markers: `never`, `dont`, `don't`, `do not`, `avoid`, `without`, `forbid`, `forbidden`, `prohibit`, `prohibited`, `stop`, `block`, `refuse`, `must not`, `should not`, `cannot`, `can't`, `nunca`, `nao`, `proibido`, `evite`, `sem`, `jamais`, `impedir`, `bloquear`.
- Permission/mandate markers: `allow`, `allowed`, `authorize`, `authorized`, `permit`, `permitted`, `always`, `ok to`, `okay to`, `free to`, `enable`, `enabled`, `may`, `can`, `autorizo`, `autorizado`, `pode`, `permitido`, `sempre`, `liberar`, `liberado`.
- Classify each text as `"prohibit"`, `"allow"`, or `"neutral"`:
  - Prohibition markers take precedence if explicit negation wraps a permission word (e.g., `"do not allow"` -> `"prohibit"`, `"never permit"` -> `"prohibit"`, `"nao pode"` -> `"prohibit"`).
  - Otherwise, if prohibition markers are present without permission override -> `"prohibit"`; if permission markers are present without prohibition markers -> `"allow"`; otherwise `"neutral"`.
- Return `True` iff one side is `"prohibit"` and the other is `"allow"`.

#### Conflict Discovery: `find_possible_conflicts(...) -> list[ConflictCandidate]`
Signature:
```python
find_possible_conflicts(
    vault_dir: Path,
    *,
    title: str,
    body: str,
    project: str | None = None,
    exclude_paths: Sequence[str] = (),
    limit: int = 3,
) -> list[ConflictCandidate]
```
Behavior:
- Scan active notes (`tier != "archive"` and `status == "active"`) scoped to:
  - Same `project` (if provided) + global `profile/` + `tech/`.
  - Skip `exclude_paths`, placeholder profile notes, `overview.md`, and `recent-activity.md`.
- Compute content tokens (excluding stopwords **and** polarity markers, so topic words like `roblox`, `studio`, `launch`, `delete`, `push` drive overlap cleanly).
- Candidate qualifies when:
  - `(shared_topic_tokens >= 2 and jaccard >= 0.20)` OR `jaccard >= 0.35`.
  - Prioritize behavioral kinds (`friction`, `rule`, `decision`, `profile`) over plain `note`/`session`.
- Compute `opposite_polarity = has_opposite_polarity(f"{title} {body}", f"{cand.title} {cand.prevention or cand.body}")`.
- Sort by `(not opposite_polarity, kind_priority, -jaccard, cand.path)` and return up to `limit` `ConflictCandidate` entries with a short single-line excerpt (`<= 140` chars).

### 4. Frictions Polarity Protection (`src/my_memory/frictions.py`)

- In `_find_matching_friction`: before accepting a candidate match (even on similar prevention text), check `has_opposite_polarity(prevention, candidate.prevention or candidate.title)`. If opposite polarity is detected, skip reinforcing that candidate.
- In `record_friction`:
  - Add optional `supersedes: str | None = None` parameter. If supplied, validate target exists *before* mutating files, and after creating/updating the friction note, call `forget_note(..., status="superseded", superseded_by=result_path)`.
  - Compute `possible_conflicts = find_possible_conflicts(...)` excluding the newly written/reinforced path and include `possible_conflicts: list[ConflictCandidate]` (and `superseded_path: str | None`) on `FrictionResult`.

### 5. Vault, Consolidate, Briefing & Profile Sync

- **`briefing.py`**:
  - Skip any note where `note.tier == "archive"` or `note.status != "active"`.
  - Include the vault-relative path in `## Guardrails` bullets:
    `- [{label}]{rec_badge} {prev_text} (\`{gn.path}\`)`
  - Increase `_GUARDRAILS_MAX_CHARS` from `900` to `1200` so including paths does not prematurely drop active guardrails.
- **`profile_sync.py`**:
  - Skip any note with `note.status != "active"` or `note.tier == "archive"`.
  - Update `_AGENT_MEMORY_RULE` to document `memory_forget` and `supersedes` / `possible_conflicts`.
- **`consolidate.py`**:
  - In `regenerate_index_md`, handle root-level `archive/` notes cleanly (count them under a global archived summary instead of putting them under `_general`).
- **`hooks.py`**:
  - Update `HOOK_TRIGGER_REMINDER` with a concise rule for revoking/superseding changed instructions and handling `possible_conflicts`.

### 6. MCP Server & CLI (`src/my_memory/mcp_server.py`, `src/my_memory/cli.py`)

- **MCP Server (8 tools total):**
  1. New tool `memory_forget(path: str, reason: str = "", purge: bool = False) -> str` returning JSON `ForgetResult`.
  2. Updated `memory_save(..., supersedes: str | None = None) -> str`:
     - If `supersedes` is provided, pre-validate with `resolve_note_target` before writing the new note.
     - After writing and indexing the new note, call `forget_note(..., status="superseded", superseded_by=note.path, reason=f"Superseded by {note.path}")`.
     - Run `find_possible_conflicts` (excluding `note.path`) and include `possible_conflicts` (and `superseded_note` when `supersedes` was used) in the returned JSON payload alongside all existing `Note` fields.
  3. Updated `memory_record_friction(..., supersedes: str | None = None) -> str` returning `FrictionResult` (including `possible_conflicts` and `superseded_path`).
  4. Updated MCP server `instructions` with clear conflict/revocation guidance.
- **CLI (`cli.py`):**
  1. New subcommand `my-memory forget <path_or_id> [--reason "..."] [--purge]` (supports `--vault`, `--json`).
  2. Update `my-memory add --supersedes <path_or_id>` to pre-validate and archive the superseded target via `forget_note`, printing confirmation (and emitting `superseded_note` + `possible_conflicts` in `--json` mode).

---

## Error Handling & Invariants

1. **Atomic pre-validation for `supersedes`:** If `supersedes` points to a missing path, ambiguous ID, vault-escaping path, or system file (`index.md`/`log.md`), fail *before* writing the new note so no orphan `.md` file is created.
2. **Path safety:** Every path operation resolves through `_safe_resolve_inside`.
3. **Zero silent data loss:** `possible_conflicts` is advisory only; `forget_note` archives by default (`purge=False`), and `purge=True` is strictly opt-in.
4. **Backward compatibility:** Existing vaults, frontmatter, SQLite databases, CLI commands, and MCP tool signatures remain 100% compatible (all new parameters are optional with safe defaults; SQLite auto-migrates on connect).

---

## Verification & Testing Plan (TDD)

Write failing tests first in `tests/test_lifecycle.py` (plus targeted additions to `tests/test_agents_and_mcp.py`, `tests/test_frictions.py`, `tests/test_cli.py`) covering:

1. `forget_note` archiving project notes, profile notes, profile frictions, and tech frictions -> file moved to archive, metadata (`status=revoked`, `revoked_reason`, `revoked_at`, `pinned=False`) persisted, removed from active `search_notes`, `build_briefing`, and `render_profile_block`, still findable with `include_archive=True`.
2. `forget_note(..., purge=True)` -> file unlinked, removed from SQLite, `purge` logged in `log.md`.
3. Target resolution by relative path and by `id`, plus error handling (not found, ambiguous `id`, path traversal, already archived, protected root files).
4. `memory_save(..., supersedes=...)` and `my-memory add --supersedes` -> pre-validation on invalid target creates no orphan note; valid target archives old note with `status=superseded` and `superseded_by=new_path`.
5. `find_possible_conflicts` -> detects overlapping active rules/guardrails with `opposite_polarity=True` for contradictory directives and `False` for related non-contradictory ones; ignores archived/revoked notes and `overview.md`/`recent-activity.md`.
6. Polarity protection in `frictions.py` -> opposite-polarity prevention does not reinforce the existing prohibition guardrail; surfaces it in `possible_conflicts`.
7. `build_briefing` includes guardrail paths and excludes revoked/superseded notes.
8. MCP server exposes 8 tools (`memory_forget` included) and end-to-end MCP/CLI flows work cleanly.
9. Full `pytest` suite passes with zero regressions.
