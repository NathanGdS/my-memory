"""Vault initialization, note creation, reading, and reinforcement on Markdown files."""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

from my_memory.config import (
    DEFAULT_PROJECT,
    DEFAULT_TTL_DAYS,
    INDEX_DIR_NAME,
    REINFORCE_EXTEND_DAYS,
    VALID_TIERS,
)
from my_memory.models import (
    Note,
    add_days_iso,
    parse_markdown_note,
    slugify,
    today_iso,
)

# Top-level Markdown files in the vault root that are catalogs/logs, not individual notes.
_ROOT_NON_NOTE_FILES = {"index.md", "log.md", "readme.md"}

_PROFILE_TEMPLATES: dict[str, tuple[str, list[str], str]] = {
    "workflow.md": (
        "Workflow Preferences",
        ["profile", "workflow"],
        "Document how you work across all projects "
        "(tooling, Git rules, testing habits, conventions).\n",
    ),
    "stack.md": (
        "Preferred Stack",
        ["profile", "stack"],
        "Document your preferred languages, package managers, and libraries.\n",
    ),
    "communication.md": (
        "Communication Style",
        ["profile", "communication"],
        "Document your preferred language, response tone, and level of detail.\n",
    ),
}

_PLACEHOLDER_BODIES: frozenset[str] = frozenset(
    " ".join(body.strip().split()).lower() for _, _, body in _PROFILE_TEMPLATES.values()
)


def is_placeholder_profile_note(note: Note) -> bool:
    """Return True if a profile note still only contains its untouched default template text."""
    if note.tier != "profile":
        return False
    lines = note.body.strip().splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    normalized = " ".join(" ".join(lines).split()).lower()
    return not normalized or normalized in _PLACEHOLDER_BODIES

_VAULT_GITIGNORE = """# Derived SQLite FTS5 index (rebuilt locally via `my-memory reindex`)
.index/
*.sqlite
*.sqlite-wal
*.sqlite-shm
"""


def _safe_resolve_inside(vault_dir: Path, rel_path: str | Path) -> Path:
    """Resolve a relative path and guarantee it stays within vault_dir."""
    vault_resolved = vault_dir.resolve()
    candidate = (vault_resolved / Path(rel_path)).resolve()
    try:
        candidate.relative_to(vault_resolved)
    except ValueError as exc:
        raise ValueError(f"Path escapes vault directory: {rel_path}") from exc
    return candidate


def _try_git_init(vault_dir: Path) -> bool:
    """Initialize a git repo in vault_dir if not already a git repo. Returns True if initialized."""
    if (vault_dir / ".git").exists():
        return False
    try:
        result = subprocess.run(
            ["git", "init"],
            cwd=vault_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0
    except FileNotFoundError:
        return False


def init_vault(vault_dir: Path, *, git_init: bool = True) -> dict[str, object]:
    """Create the vault directory structure idempotently without overwriting existing files."""
    vault_dir = vault_dir.resolve()
    created: list[str] = []

    for subdir in ("profile", "projects", INDEX_DIR_NAME):
        d = vault_dir / subdir
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            created.append(f"{subdir}/")

    gitignore_path = vault_dir / ".gitignore"
    if not gitignore_path.exists():
        gitignore_path.write_text(_VAULT_GITIGNORE, encoding="utf-8")
        created.append(".gitignore")

    index_md = vault_dir / "index.md"
    if not index_md.exists():
        index_md.write_text(
            "# Memory Index\n\n"
            "_Automatic vault catalog. Updated via `my-memory consolidate`._\n",
            encoding="utf-8",
        )
        created.append("index.md")

    log_md = vault_dir / "log.md"
    if not log_md.exists():
        log_md.write_text(
            f"# Memory Log\n\n## [{today_iso()}] init | Vault initialized\n",
            encoding="utf-8",
        )
        created.append("log.md")

    today = today_iso()
    for filename, (title, tags, body) in _PROFILE_TEMPLATES.items():
        target = vault_dir / "profile" / filename
        if not target.exists():
            note = Note(
                path=f"profile/{filename}",
                id=f"profile-{target.stem}",
                title=title,
                tier="profile",
                kind="profile",
                project=None,
                tags=tags,
                created_at=today,
                last_accessed=today,
                expires_at=None,
                hits=0,
                pinned=True,
                supersedes=None,
                body=body,
            )
            target.write_text(note.to_markdown(), encoding="utf-8")
            created.append(f"profile/{filename}")

    git_initialized = _try_git_init(vault_dir) if git_init else False
    return {
        "vault_dir": str(vault_dir),
        "created": created,
        "git_initialized": git_initialized,
    }


def _target_directory(
    vault_dir: Path,
    tier: str,
    project: str | None,
    kind: str,
    *,
    stack_bucket: str | None = None,
) -> Path:
    if tier == "profile":
        if kind == "friction":
            return vault_dir / "profile" / "frictions"
        return vault_dir / "profile"
    if tier == "tech":
        bucket = slugify(stack_bucket or "general", max_len=32)
        return vault_dir / "tech" / bucket
    proj_slug = slugify(project or DEFAULT_PROJECT, max_len=48)
    proj_dir = vault_dir / "projects" / proj_slug
    if tier == "short":
        return proj_dir / "short"
    if tier == "archive":
        return proj_dir / "archive"
    if tier == "long":
        if kind == "decision":
            return proj_dir / "long" / "decisions"
        if kind == "gotcha":
            return proj_dir / "long" / "gotchas"
        if kind == "friction":
            return proj_dir / "long" / "frictions"
        return proj_dir / "long"
    raise ValueError(f"Unsupported tier: {tier}")


def _unique_note_path(target_dir: Path, base_stem: str) -> Path:
    candidate = target_dir / f"{base_stem}.md"
    counter = 2
    while candidate.exists():
        candidate = target_dir / f"{base_stem}-{counter}.md"
        counter += 1
    return candidate


def create_note(
    vault_dir: Path,
    *,
    title: str,
    body: str,
    project: str | None = None,
    tier: str = "short",
    kind: str = "note",
    tags: list[str] | None = None,
    ttl_days: int = DEFAULT_TTL_DAYS,
    pinned: bool = False,
    supersedes: str | None = None,
    category: str | None = None,
    prevention: str | None = None,
    recurrence: int = 0,
    stack: list[str] | None = None,
    seen_in_projects: list[str] | None = None,
    today: dt.date | None = None,
) -> Note:
    """Create and persist a new Markdown note inside the vault."""
    tier_norm = tier.strip().lower()
    if tier_norm not in VALID_TIERS:
        raise ValueError(f"Invalid tier '{tier}'. Choose one of: {', '.join(VALID_TIERS)}")

    kind_norm = kind.strip().lower() or ("profile" if tier_norm == "profile" else "note")
    ref_date = today or dt.date.today()
    date_str = ref_date.isoformat()

    clean_stack = list(dict.fromkeys(s.strip().lower() for s in (stack or []) if s.strip()))
    clean_seen = list(dict.fromkeys(slugify(p, max_len=48) for p in (seen_in_projects or []) if p.strip()))

    proj_norm: str | None
    if tier_norm == "profile":
        proj_norm = None
        pinned = True
    elif tier_norm == "tech":
        proj_norm = None
    else:
        proj_norm = slugify(project or DEFAULT_PROJECT, max_len=48)

    stack_bucket = clean_stack[0] if clean_stack else None
    target_dir = _target_directory(vault_dir, tier_norm, proj_norm, kind_norm, stack_bucket=stack_bucket)
    target_dir.mkdir(parents=True, exist_ok=True)

    title_slug = slugify(title)
    base_stem = title_slug if tier_norm in ("profile", "long", "tech") else f"{date_str}-{title_slug}"
    file_path = _unique_note_path(target_dir, base_stem)
    rel_posix = file_path.relative_to(vault_dir.resolve()).as_posix()

    expires_at: str | None = None
    if tier_norm == "short" and not pinned:
        expires_at = add_days_iso(ref_date, ttl_days)

    clean_tags = [t.strip().lstrip("#") for t in (tags or []) if t.strip()]

    note = Note(
        path=rel_posix,
        id=file_path.stem,
        title=title.strip(),
        tier=tier_norm,
        kind=kind_norm,
        project=proj_norm,
        tags=clean_tags,
        created_at=date_str,
        last_accessed=date_str,
        expires_at=expires_at,
        hits=0,
        pinned=pinned,
        supersedes=supersedes,
        category=category.strip().lower() if category else None,
        prevention=prevention.strip() if prevention else None,
        recurrence=int(recurrence) if recurrence else (1 if kind_norm == "friction" else 0),
        stack=clean_stack,
        seen_in_projects=clean_seen,
        body=body.strip(),
    )
    file_path.write_text(note.to_markdown(), encoding="utf-8")
    return note


def list_note_files(vault_dir: Path) -> list[Path]:
    """Return all Markdown note files in the vault, excluding hidden dirs and root catalogs."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        return []

    results: list[Path] = []
    for path in sorted(vault_resolved.rglob("*.md")):
        rel = path.relative_to(vault_resolved)
        parts = rel.parts
        # Skip hidden directories (.git, .index, .obsidian, etc.)
        if any(part.startswith(".") for part in parts):
            continue
        # Skip root-level catalog/log files
        if len(parts) == 1 and parts[0].lower() in _ROOT_NON_NOTE_FILES:
            continue
        # Skip per-project handoff.md (managed separately in Passo 2)
        if len(parts) == 3 and parts[0] == "projects" and parts[2].lower() == "handoff.md":
            continue
        results.append(path)
    return results


def read_note(
    vault_dir: Path,
    rel_path: str,
    *,
    reinforce: bool = True,
    extend_days: int = REINFORCE_EXTEND_DAYS,
    today: dt.date | None = None,
) -> Note:
    """Read a note by vault-relative path, optionally reinforcing hits and TTL in the .md file."""
    file_path = _safe_resolve_inside(vault_dir, rel_path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Note not found: {rel_path}")

    rel_posix = file_path.relative_to(vault_dir.resolve()).as_posix()
    raw = file_path.read_text(encoding="utf-8")
    note = parse_markdown_note(raw, rel_posix)

    if reinforce:
        reinforce_note_file(vault_dir, note, extend_days=extend_days, today=today)
    return note


def reinforce_note_file(
    vault_dir: Path,
    note: Note,
    *,
    extend_days: int = REINFORCE_EXTEND_DAYS,
    today: dt.date | None = None,
) -> Note:
    """Increment hits, update last_accessed, extend expires_at (for unpinned short notes), and save."""
    ref_date = today or dt.date.today()
    note.hits += 1
    note.last_accessed = ref_date.isoformat()

    if note.tier == "short" and not note.pinned:
        # Renew TTL to max(current expires_at, today) + extend_days, or today + extend_days
        # Simplest & clearest rule from HANDOFF: extend from today (or current expires_at if later?
        # Let's renew to at least today + extend_days, and if already later, keep max(current, today + extend_days)
        # Wait: HANDOFF says "renova o prazo (+7d)" / "estende expires_at em +7d".
        # Using max(existing_date, ref_date) + extend_days? Wait: if a note is accessed 5 times in one day,
        # we probably don't want expires_at jumping +35d in 1 minute, OR maybe extending from ref_date + extend_days
        # is safer and bounded. Actually, let's check:
        # If expires_at is 2026-12-24 and today is 2026-12-20, renewing to today + 7d = 2026-12-27 extends it cleanly
        # without unbounded explosion on repeated searches in the same minute!
        # And if expires_at was set to 14d (2026-12-31) and today is 2026-12-18, we shouldn't shrink it!
        candidate = ref_date + dt.timedelta(days=extend_days)
        if note.expires_at:
            try:
                existing = dt.date.fromisoformat(note.expires_at[:10])
                if existing > candidate:
                    candidate = existing
            except ValueError:
                pass
        note.expires_at = candidate.isoformat()

    file_path = _safe_resolve_inside(vault_dir, note.path)
    file_path.write_text(note.to_markdown(), encoding="utf-8")
    return note
