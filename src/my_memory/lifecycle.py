"""Note lifecycle operations: revocation/superseding, polarity checks, and zero-LLM conflict hints."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from my_memory.config import DEFAULT_TTL_DAYS
from my_memory.consolidate import append_log_entries
from my_memory.index import delete_note, upsert_note
from my_memory.models import Note, parse_markdown_note, slugify
from my_memory.sanitize import sanitize_secrets
from my_memory.vault import (
    _ROOT_NON_NOTE_FILES,
    _safe_resolve_inside,
    create_note,
    is_placeholder_profile_note,
    list_note_files,
)

_WORD_RE = re.compile(r"[a-z0-9]+")

_NEGATED_PERMISSION_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|cannot|can'?t|must\s+not|should\s+not|will\s+not|"
    r"nao|nunca|jamais)\s+(?:ever\s+)?(?:allow|allowed|authorize|authorized|permit|permitted|"
    r"enable|enabled|pode|permitir|autorizar|liberar)\b"
)

_PROHIBIT_PHRASES: tuple[str, ...] = (
    "do not",
    "must not",
    "should not",
    "will not",
    "nao pode",
)

_PROHIBIT_WORDS: frozenset[str] = frozenset(
    {
        "never",
        "dont",
        "avoid",
        "without",
        "forbid",
        "forbidden",
        "prohibit",
        "prohibited",
        "refuse",
        "cannot",
        "cant",
        "nunca",
        "nao",
        "proibido",
        "proibida",
        "evite",
        "evitar",
        "sem",
        "jamais",
        "impedir",
        "bloquear",
    }
)

_ALLOW_PHRASES: tuple[str, ...] = (
    "ok to",
    "okay to",
    "free to",
    "go ahead",
)

_ALLOW_WORDS: frozenset[str] = frozenset(
    {
        "allow",
        "allowed",
        "allowing",
        "authorize",
        "authorized",
        "authorizing",
        "permit",
        "permitted",
        "always",
        "enable",
        "enabled",
        "autorizo",
        "autorizado",
        "autorizada",
        "pode",
        "permitido",
        "permitida",
        "sempre",
        "liberar",
        "liberado",
        "liberada",
    }
)

_TOPIC_STOPWORDS: frozenset[str] = frozenset(
    {
        # English
        "the", "and", "for", "with", "that", "this", "from", "into", "when", "then",
        "than", "not", "before", "after", "only", "just", "use", "using", "make",
        "sure", "user", "agent", "should", "must", "need", "have", "has", "was",
        "were", "are", "been", "being", "they", "them", "their", "your", "rule",
        "note", "now", "here", "there", "also", "still", "will", "would", "could",
        # Portuguese
        "para", "com", "que", "uma", "uns", "das", "dos", "nos", "nas", "por",
        "como", "mais", "mas", "sim", "isso", "esse", "esta", "este", "usuario",
        "agente", "fazer", "antes", "depois", "agora", "regra", "nota",
    }
) | _PROHIBIT_WORDS | _ALLOW_WORDS

_BEHAVIORAL_KINDS: frozenset[str] = frozenset({"friction", "rule", "decision", "profile"})


@dataclass
class ForgetResult:
    """Outcome of revoking, superseding, or purging a note."""

    action: str  # archived | purged
    old_path: str
    new_path: str | None
    status: str  # revoked | superseded | purged
    title: str
    reason: str | None
    purged: bool


@dataclass
class ConflictCandidate:
    """Advisory hint about an existing active note that may conflict with a new note."""

    path: str
    title: str
    tier: str
    kind: str
    excerpt: str
    opposite_polarity: bool


def _normalize_ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()


def _polarity_tokens(norm_text: str) -> set[str]:
    collapsed = norm_text.replace("'", "").replace("\u2019", "")
    return set(_WORD_RE.findall(collapsed))


def classify_polarity(text: str) -> str:
    """Classify a directive's polarity as 'prohibit', 'allow', or 'neutral'."""
    norm = _normalize_ascii(text)
    if not norm.strip():
        return "neutral"

    if _NEGATED_PERMISSION_RE.search(norm):
        return "prohibit"

    tokens = _polarity_tokens(norm)
    has_prohibit = bool(tokens & _PROHIBIT_WORDS) or any(p in norm for p in _PROHIBIT_PHRASES)
    has_allow = bool(tokens & _ALLOW_WORDS) or any(p in norm for p in _ALLOW_PHRASES)

    if has_prohibit and not has_allow:
        return "prohibit"
    if has_allow and not has_prohibit:
        return "allow"
    if has_prohibit and has_allow:
        return "prohibit"
    return "neutral"


def has_opposite_polarity(text_a: str, text_b: str) -> bool:
    """Return True when one directive prohibits and the other permits/mandates."""
    pol_a = classify_polarity(text_a)
    pol_b = classify_polarity(text_b)
    return (pol_a == "prohibit" and pol_b == "allow") or (pol_a == "allow" and pol_b == "prohibit")


def _topic_tokens(text: str) -> set[str]:
    norm = _normalize_ascii(text)
    return {tok for tok in _WORD_RE.findall(norm) if len(tok) >= 3 and tok not in _TOPIC_STOPWORDS}


def _is_protected_rel_path(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    if not parts:
        return True
    if any(part.startswith(".") for part in parts):
        return True
    if len(parts) == 1 and parts[0].lower() in _ROOT_NON_NOTE_FILES:
        return True
    if len(parts) == 3 and parts[0] == "projects" and parts[2].lower() == "handoff.md":
        return True
    return False


def _unique_archive_dest(archive_dir: Path, filename: str) -> Path:
    stem = Path(filename).stem
    suffix = Path(filename).suffix or ".md"
    candidate = archive_dir / f"{stem}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = archive_dir / f"{stem}-{counter}{suffix}"
        counter += 1
    return candidate


def resolve_note_target(
    vault_dir: Path,
    target: str,
    *,
    include_archive: bool = False,
) -> Path:
    """Resolve a vault-relative note path or note ID to a safe, non-protected Markdown file path."""
    cleaned = (target or "").strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("Target note path or id must be non-empty.")

    vault_resolved = vault_dir.resolve()

    # Check direct relative path first (also rejects vault-escaping paths like ../foo.md)
    if "/" in cleaned or cleaned.endswith(".md") or cleaned.startswith("."):
        candidate = _safe_resolve_inside(vault_resolved, cleaned)
        rel_posix = candidate.relative_to(vault_resolved).as_posix()
        if _is_protected_rel_path(rel_posix):
            raise ValueError(f"Cannot modify protected vault file: {rel_posix}")
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Note not found: {cleaned}")

    # Single-segment target: reject protected root catalog names immediately
    if cleaned.lower() in _ROOT_NON_NOTE_FILES or f"{cleaned.lower()}.md" in _ROOT_NON_NOTE_FILES:
        raise ValueError(f"Cannot modify protected vault file: {cleaned}")

    # Match by note ID or filename stem across vault notes
    active_matches: list[Path] = []
    archived_matches: list[Path] = []
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        try:
            note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        except OSError:
            continue
        if note.id == cleaned or fpath.stem == cleaned:
            if note.tier == "archive" or note.status != "active":
                archived_matches.append(fpath)
            else:
                active_matches.append(fpath)

    if len(active_matches) == 1:
        return active_matches[0]
    if len(active_matches) > 1:
        rels = ", ".join(p.relative_to(vault_resolved).as_posix() for p in active_matches)
        raise ValueError(f"Ambiguous note id '{cleaned}'; specify exact path: {rels}")

    if include_archive or archived_matches:
        if len(archived_matches) == 1:
            return archived_matches[0]
        if len(archived_matches) > 1:
            rels = ", ".join(p.relative_to(vault_resolved).as_posix() for p in archived_matches)
            raise ValueError(f"Ambiguous archived note id '{cleaned}'; specify exact path: {rels}")

    raise FileNotFoundError(f"Note not found: {cleaned}")


def forget_note(
    vault_dir: Path,
    target: str,
    *,
    reason: str = "",
    purge: bool = False,
    status: str = "revoked",
    superseded_by: str | None = None,
    today: dt.date | None = None,
) -> ForgetResult:
    """Archive (soft-revoke/supersede) or permanently purge a note from the vault and SQLite index."""
    vault_resolved = vault_dir.resolve()
    file_path = resolve_note_target(vault_resolved, target, include_archive=purge)
    old_rel = file_path.relative_to(vault_resolved).as_posix()
    note = parse_markdown_note(file_path.read_text(encoding="utf-8"), old_rel)

    date_str = (today or dt.date.today()).isoformat()
    clean_reason = sanitize_secrets((reason or "").strip()) or None

    if purge:
        file_path.unlink()
        delete_note(vault_resolved, old_rel)
        reason_suffix = f" ({clean_reason})" if clean_reason else ""
        append_log_entries(
            vault_resolved,
            [f"## [{date_str}] purge | {note.title} (`{old_rel}`){reason_suffix}"],
        )
        return ForgetResult(
            action="purged",
            old_path=old_rel,
            new_path=None,
            status="purged",
            title=note.title,
            reason=clean_reason,
            purged=True,
        )

    if note.tier == "archive" and note.status in ("revoked", "superseded"):
        raise ValueError(
            f"Note '{old_rel}' is already archived ({note.status}). Pass purge=True to delete permanently."
        )

    status_norm = status.strip().lower()
    if status_norm not in ("revoked", "superseded"):
        raise ValueError(f"Invalid forget status '{status}'. Expected 'revoked' or 'superseded'.")

    if note.project:
        archive_dir = vault_resolved / "projects" / slugify(note.project, max_len=48) / "archive"
    else:
        archive_dir = vault_resolved / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    dest_path = _unique_archive_dest(archive_dir, file_path.name)
    new_rel = dest_path.relative_to(vault_resolved).as_posix()

    note.tier = "archive"
    note.pinned = False
    note.expires_at = None
    note.status = status_norm
    note.superseded_by = superseded_by.strip() if superseded_by and superseded_by.strip() else None
    note.revoked_reason = clean_reason
    note.revoked_at = date_str
    note.path = new_rel

    dest_path.write_text(note.to_markdown(), encoding="utf-8")
    if file_path.resolve() != dest_path.resolve() and file_path.exists():
        file_path.unlink()

    delete_note(vault_resolved, old_rel)
    upsert_note(vault_resolved, note)

    log_verb = "supersede" if status_norm == "superseded" else "revoke"
    reason_suffix = f" — {clean_reason}" if clean_reason else ""
    append_log_entries(
        vault_resolved,
        [f"## [{date_str}] {log_verb} | {note.title} (`{old_rel}` -> `{new_rel}`){reason_suffix}"],
    )

    return ForgetResult(
        action="archived",
        old_path=old_rel,
        new_path=new_rel,
        status=status_norm,
        title=note.title,
        reason=clean_reason,
        purged=False,
    )


def _single_line_excerpt(note: Note, max_chars: int = 140) -> str:
    if note.prevention:
        raw = note.prevention
    else:
        lines = note.body.strip().splitlines()
        if lines and lines[0].lstrip().startswith("# "):
            lines = lines[1:]
        raw = " ".join(ln.strip() for ln in lines if ln.strip()) or note.title
    raw = " ".join(raw.split()).strip()
    if len(raw) <= max_chars:
        return raw
    return raw[: max_chars - 3].rstrip() + "..."


def find_possible_conflicts(
    vault_dir: Path,
    *,
    title: str,
    body: str,
    project: str | None = None,
    exclude_paths: Sequence[str] = (),
    limit: int = 3,
) -> list[ConflictCandidate]:
    """Find active notes/guardrails in scope that overlap strongly or have opposite polarity."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists() or limit <= 0:
        return []

    query_text = f"{title} {body}".strip()
    q_tokens = _topic_tokens(query_text)
    if not q_tokens:
        return []

    proj_slug = slugify(project, max_len=48) if project and project.strip() else None
    excluded = {p.replace("\\", "/") for p in exclude_paths if p}

    scored: list[tuple[tuple[int, int, float, str], ConflictCandidate]] = []
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        if rel_posix in excluded:
            continue
        if fpath.name in ("overview.md", "recent-activity.md"):
            continue
        try:
            note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        except OSError:
            continue

        if note.tier == "archive" or note.status != "active":
            continue
        if is_placeholder_profile_note(note):
            continue
        if proj_slug and note.tier not in ("profile", "tech") and note.project != proj_slug:
            continue

        cand_text = f"{note.title} {note.prevention or note.body}"
        c_tokens = _topic_tokens(cand_text)
        if not c_tokens:
            continue

        shared = len(q_tokens & c_tokens)
        union = len(q_tokens | c_tokens)
        jaccard = shared / union if union else 0.0
        overlap = shared / min(len(q_tokens), len(c_tokens))

        opposite = has_opposite_polarity(query_text, cand_text)

        qualifies = (
            (shared >= 2 and (jaccard >= 0.20 or overlap >= 0.35))
            or jaccard >= 0.35
            or (opposite and shared >= 2)
        )
        if not qualifies:
            continue

        kind_prio = 0 if note.kind in _BEHAVIORAL_KINDS else 1
        candidate = ConflictCandidate(
            path=rel_posix,
            title=note.title,
            tier=note.tier,
            kind=note.kind,
            excerpt=_single_line_excerpt(note),
            opposite_polarity=opposite,
        )
        sort_key = (0 if opposite else 1, kind_prio, -jaccard, rel_posix)
        scored.append((sort_key, candidate))

    scored.sort(key=lambda item: item[0])
    return [cand for _, cand in scored[:limit]]


def save_note_with_lifecycle(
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
    today: dt.date | None = None,
) -> tuple[Note, ForgetResult | None, list[ConflictCandidate]]:
    """Create and index a note, atomically superseding an older note if requested and detecting conflicts."""
    vault_resolved = vault_dir.resolve()
    sup_rel: str | None = None
    if supersedes and supersedes.strip():
        sup_file = resolve_note_target(vault_resolved, supersedes, include_archive=False)
        sup_rel = sup_file.relative_to(vault_resolved).as_posix()

    note = create_note(
        vault_resolved,
        title=title,
        body=body,
        project=project,
        tier=tier,
        kind=kind,
        tags=tags or [],
        ttl_days=ttl_days,
        pinned=pinned,
        supersedes=sup_rel,
        today=today,
    )
    upsert_note(vault_resolved, note)

    sup_res: ForgetResult | None = None
    if sup_rel and sup_rel != note.path:
        sup_res = forget_note(
            vault_resolved,
            sup_rel,
            reason=f"Superseded by {note.path}",
            status="superseded",
            superseded_by=note.path,
            today=today,
        )

    conflicts = find_possible_conflicts(
        vault_resolved,
        title=note.title,
        body=note.body,
        project=note.project,
        exclude_paths=[note.path],
    )
    return note, sup_res, conflicts
