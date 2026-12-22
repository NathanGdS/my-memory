"""Structured frustration recording, recurrence detection, and cross-project promotion."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from my_memory.config import (
    DEFAULT_PROJECT,
    FRICTION_CATEGORIES,
    FRICTION_MATCH_SIMILARITY_THRESHOLD,
    FRICTION_PROMOTE_PROJECTS_THRESHOLD,
    GLOBAL_DEFAULT_FRICTION_CATEGORIES,
    VALID_FRICTION_SCOPES,
)
from my_memory.consolidate import append_log_entries
from my_memory.index import delete_note, upsert_note
from my_memory.lifecycle import (
    ConflictCandidate,
    find_possible_conflicts,
    forget_note,
    has_opposite_polarity,
    resolve_note_target,
)
from my_memory.models import Note, parse_markdown_note, slugify, today_iso
from my_memory.sanitize import sanitize_secrets
from my_memory.vault import _unique_note_path, create_note, init_vault, list_note_files

_WORD_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS: frozenset[str] = frozenset(
    {
        # English
        "the", "and", "for", "with", "that", "this", "from", "into", "when", "then",
        "than", "not", "without", "before", "after", "only", "just", "use", "using",
        "make", "sure", "user", "agent", "should", "must", "need", "have", "has",
        "was", "were", "are", "been", "being", "they", "them", "their", "your",
        # Portuguese
        "para", "com", "sem", "que", "uma", "uns", "das", "dos", "nos", "nas",
        "por", "como", "mais", "mas", "nao", "sim", "isso", "esse", "esta", "este",
        "usuario", "agente", "fazer", "antes", "depois", "sempre", "nunca",
    }
)


@dataclass
class FrictionResult:
    """Outcome of recording or reinforcing a user frustration."""

    action: str  # created | reinforced | promoted_to_global
    path: str
    title: str
    tier: str
    category: str
    prevention: str
    recurrence: int
    pinned: bool
    notice: str
    project: str | None = None
    previous_path: str | None = None
    superseded_path: str | None = None
    stack: list[str] = field(default_factory=list)
    seen_in_projects: list[str] = field(default_factory=list)
    possible_conflicts: list[ConflictCandidate] = field(default_factory=list)


def _norm_tokens(text: str) -> set[str]:
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    return {tok for tok in _WORD_RE.findall(ascii_text) if len(tok) >= 3 and tok not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _clean_text(value: str, field_name: str) -> str:
    cleaned = sanitize_secrets((value or "").strip())
    if not cleaned:
        raise ValueError(f"Field '{field_name}' must be non-empty.")
    return cleaned


def _normalize_stack(stack: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in stack or []:
        for part in str(raw).split(","):
            tok = slugify(part.strip(), max_len=32) if part.strip() else ""
            if tok and tok != "note" and tok not in out:
                out.append(tok)
    return out


def _resolve_routing(
    *,
    category: str,
    scope: str,
    project: str | None,
    stack: list[str],
) -> tuple[str, str | None, list[str]]:
    """Determine (tier, project_slug, normalized_stack) for a new friction note."""
    proj_slug = slugify(project, max_len=48) if project and project.strip() else None

    if scope == "global":
        return "profile", None, stack
    if scope == "tech":
        eff_stack = stack if stack else ["general"]
        return "tech", None, eff_stack
    if scope == "project":
        return "long", proj_slug or DEFAULT_PROJECT, stack

    # scope == "auto"
    if category in GLOBAL_DEFAULT_FRICTION_CATEGORIES:
        return "profile", None, stack
    if category == "tech":
        eff_stack = stack if stack else ["general"]
        return "tech", None, eff_stack
    if proj_slug:
        return "long", proj_slug, stack
    return "profile", None, stack


def _render_friction_body(
    *,
    title: str,
    prevention: str,
    what_happened: str,
    root_cause: str,
    date_str: str,
    project_label: str,
) -> str:
    return (
        f"# {title}\n\n"
        f"## Prevention Rule\n"
        f"{prevention}\n\n"
        f"## What Happened\n"
        f"{what_happened}\n\n"
        f"## Root Cause\n"
        f"{root_cause}\n\n"
        f"## Occurrences\n"
        f"- `{date_str}` (`{project_label}`): {what_happened}\n"
    )


def _append_occurrence(body: str, *, date_str: str, project_label: str, what_happened: str) -> str:
    bullet = f"- `{date_str}` (`{project_label}`): {what_happened}"
    if "## Occurrences" in body:
        return body.rstrip() + "\n" + bullet + "\n"
    return body.rstrip() + "\n\n## Occurrences\n" + bullet + "\n"


def list_frictions(
    vault_dir: Path,
    *,
    category: str | None = None,
    project: str | None = None,
    tier: str | None = None,
    include_archive: bool = False,
) -> list[Note]:
    """Return friction notes in the vault sorted by recurrence desc, pinned desc, last_accessed desc."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        return []

    cat_filter = category.strip().lower() if category and category.strip() else None
    if cat_filter and cat_filter not in FRICTION_CATEGORIES:
        raise ValueError(
            f"Invalid friction category '{category}'. Choose one of: {', '.join(FRICTION_CATEGORIES)}"
        )
    proj_filter = slugify(project, max_len=48) if project and project.strip() else None
    tier_filter = tier.strip().lower() if tier and tier.strip() else None

    out: list[Note] = []
    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        try:
            note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        except OSError:
            continue
        if note.kind != "friction":
            continue
        if not include_archive and (note.tier == "archive" or note.status != "active"):
            continue
        if cat_filter and note.category != cat_filter:
            continue
        if tier_filter and note.tier != tier_filter:
            continue
        if proj_filter:
            in_proj = note.project == proj_filter or proj_filter in note.seen_in_projects
            if not in_proj and note.tier not in ("profile", "tech"):
                continue
        out.append(note)

    out.sort(key=lambda n: (-int(n.recurrence), -int(n.pinned), -(int(n.last_accessed.replace("-", "") or "0") if n.last_accessed[:4].isdigit() else 0), n.path))
    return out


def _find_matching_friction(
    vault_dir: Path,
    *,
    category: str,
    title: str,
    prevention: str,
    exclude_paths: set[str] | None = None,
    threshold: float = FRICTION_MATCH_SIMILARITY_THRESHOLD,
) -> Note | None:
    """Find an active friction note in the same category matching by exact slug or token overlap."""
    target_slug = slugify(title)
    new_full = _norm_tokens(f"{title} {prevention}")
    new_prev = _norm_tokens(prevention)
    excluded = exclude_paths or set()

    best_note: Note | None = None
    best_score = 0.0

    for note in list_frictions(vault_dir, category=category, include_archive=False):
        if note.path in excluded:
            continue
        cand_prev = note.prevention or ""
        if has_opposite_polarity(prevention, cand_prev or note.title):
            continue
        if slugify(note.title) == target_slug:
            return note
        cand_full = _norm_tokens(f"{note.title} {cand_prev}")
        score = max(
            _jaccard(new_full, cand_full),
            _jaccard(new_prev, _norm_tokens(cand_prev)),
        )
        if score >= threshold and score > best_score:
            best_score = score
            best_note = note

    return best_note


def _build_notice(action: str, category: str, prevention: str, recurrence: int) -> str:
    short_prev = prevention if len(prevention) <= 140 else prevention[:137].rstrip() + "..."
    if action == "promoted_to_global":
        return f"Reinforced friction [{category}] (x{recurrence}, promoted to global): {short_prev}"
    if action == "reinforced":
        return f"Reinforced friction [{category}] (x{recurrence}): {short_prev}"
    return f"Recorded friction [{category}]: {short_prev}"


def record_friction(
    vault_dir: Path,
    *,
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
    today: dt.date | None = None,
) -> FrictionResult:
    """Record a new structured frustration or reinforce/promote a recurring one."""
    vault_resolved = vault_dir.resolve()
    if not vault_resolved.exists():
        init_vault(vault_resolved)

    cat_norm = (category or "").strip().lower()
    if cat_norm not in FRICTION_CATEGORIES:
        raise ValueError(
            f"Invalid friction category '{category}'. Choose one of: {', '.join(FRICTION_CATEGORIES)}"
        )

    scope_norm = (scope or "auto").strip().lower()
    if scope_norm not in VALID_FRICTION_SCOPES:
        raise ValueError(
            f"Invalid friction scope '{scope}'. Choose one of: {', '.join(VALID_FRICTION_SCOPES)}"
        )

    clean_title = _clean_text(title, "title")
    clean_what = _clean_text(what_happened, "what_happened")
    clean_cause = _clean_text(root_cause, "root_cause")
    clean_prev = _clean_text(prevention, "prevention")

    ref_date = today or dt.date.today()
    date_str = ref_date.isoformat()
    proj_slug = slugify(project, max_len=48) if project and project.strip() else None
    project_label = proj_slug or "global"
    clean_stack = _normalize_stack(stack)

    extra_tags = [t.strip().lstrip("#").lower() for t in (tags or []) if t and t.strip()]
    merged_tags = list(dict.fromkeys(["friction", cat_norm, *clean_stack, *extra_tags]))

    # Pre-validate supersedes target BEFORE writing or mutating any note
    sup_target_rel: str | None = None
    if supersedes and supersedes.strip():
        sup_file = resolve_note_target(vault_resolved, supersedes, include_archive=False)
        sup_target_rel = sup_file.relative_to(vault_resolved).as_posix()

    matched = _find_matching_friction(
        vault_resolved,
        category=cat_norm,
        title=clean_title,
        prevention=clean_prev,
        exclude_paths={sup_target_rel} if sup_target_rel else None,
    )

    if matched is not None:
        old_path = matched.path
        old_file = vault_resolved / old_path

        matched.recurrence = max(1, int(matched.recurrence)) + 1
        matched.last_accessed = date_str
        matched.pinned = True
        if not matched.prevention:
            matched.prevention = clean_prev
        if proj_slug and proj_slug not in matched.seen_in_projects:
            matched.seen_in_projects.append(proj_slug)
        for st in clean_stack:
            if st not in matched.stack:
                matched.stack.append(st)
        for tg in merged_tags:
            if tg not in matched.tags:
                matched.tags.append(tg)
        matched.body = _append_occurrence(
            matched.body,
            date_str=date_str,
            project_label=project_label,
            what_happened=clean_what,
        )

        # Promote cross-project long/ friction to global profile/frictions/
        should_promote = (
            matched.tier == "long"
            and len(matched.seen_in_projects) >= FRICTION_PROMOTE_PROJECTS_THRESHOLD
        )
        if should_promote:
            dest_dir = vault_resolved / "profile" / "frictions"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_file = _unique_note_path(dest_dir, slugify(matched.title))
            new_rel = dest_file.relative_to(vault_resolved).as_posix()

            matched.tier = "profile"
            matched.project = None
            matched.pinned = True
            matched.expires_at = None
            matched.path = new_rel

            dest_file.write_text(matched.to_markdown(), encoding="utf-8")
            if old_file.is_file() and old_file.resolve() != dest_file.resolve():
                old_file.unlink()
            delete_note(vault_resolved, old_path)
            upsert_note(vault_resolved, matched)
            append_log_entries(
                vault_resolved,
                [f"## [{date_str}] promote-friction | {matched.title} (`{old_path}` -> `{new_rel}`)"],
            )
            superseded_new_path: str | None = None
            if sup_target_rel and sup_target_rel != new_rel:
                f_res = forget_note(
                    vault_resolved,
                    sup_target_rel,
                    reason=f"Superseded by {new_rel}",
                    status="superseded",
                    superseded_by=new_rel,
                    today=ref_date,
                )
                superseded_new_path = f_res.new_path

            conflicts = find_possible_conflicts(
                vault_resolved,
                title=matched.title,
                body=matched.prevention or clean_prev,
                project=proj_slug,
                exclude_paths=[new_rel],
            )
            notice = _build_notice("promoted_to_global", cat_norm, matched.prevention or clean_prev, matched.recurrence)
            return FrictionResult(
                action="promoted_to_global",
                path=new_rel,
                previous_path=old_path,
                superseded_path=superseded_new_path,
                title=matched.title,
                tier=matched.tier,
                category=cat_norm,
                prevention=matched.prevention or clean_prev,
                recurrence=matched.recurrence,
                pinned=matched.pinned,
                notice=notice,
                project=matched.project,
                stack=list(matched.stack),
                seen_in_projects=list(matched.seen_in_projects),
                possible_conflicts=conflicts,
            )

        old_file.write_text(matched.to_markdown(), encoding="utf-8")
        upsert_note(vault_resolved, matched)
        superseded_new_path = None
        if sup_target_rel and sup_target_rel != matched.path:
            f_res = forget_note(
                vault_resolved,
                sup_target_rel,
                reason=f"Superseded by {matched.path}",
                status="superseded",
                superseded_by=matched.path,
                today=ref_date,
            )
            superseded_new_path = f_res.new_path

        conflicts = find_possible_conflicts(
            vault_resolved,
            title=matched.title,
            body=matched.prevention or clean_prev,
            project=proj_slug,
            exclude_paths=[matched.path],
        )
        notice = _build_notice("reinforced", cat_norm, matched.prevention or clean_prev, matched.recurrence)
        return FrictionResult(
            action="reinforced",
            path=matched.path,
            superseded_path=superseded_new_path,
            title=matched.title,
            tier=matched.tier,
            category=cat_norm,
            prevention=matched.prevention or clean_prev,
            recurrence=matched.recurrence,
            pinned=matched.pinned,
            notice=notice,
            project=matched.project,
            stack=list(matched.stack),
            seen_in_projects=list(matched.seen_in_projects),
            possible_conflicts=conflicts,
        )

    # Create a brand new structured friction note
    tier, target_proj, eff_stack = _resolve_routing(
        category=cat_norm,
        scope=scope_norm,
        project=proj_slug,
        stack=clean_stack,
    )
    seen = [proj_slug] if proj_slug else []
    pinned = tier == "profile"
    body = _render_friction_body(
        title=clean_title,
        prevention=clean_prev,
        what_happened=clean_what,
        root_cause=clean_cause,
        date_str=date_str,
        project_label=project_label,
    )

    note = create_note(
        vault_resolved,
        title=clean_title,
        body=body,
        project=target_proj,
        tier=tier,
        kind="friction",
        tags=merged_tags,
        pinned=pinned,
        supersedes=sup_target_rel,
        category=cat_norm,
        prevention=clean_prev,
        recurrence=1,
        stack=eff_stack,
        seen_in_projects=seen,
        today=ref_date,
    )
    upsert_note(vault_resolved, note)

    superseded_new_path = None
    if sup_target_rel and sup_target_rel != note.path:
        f_res = forget_note(
            vault_resolved,
            sup_target_rel,
            reason=f"Superseded by {note.path}",
            status="superseded",
            superseded_by=note.path,
            today=ref_date,
        )
        superseded_new_path = f_res.new_path

    conflicts = find_possible_conflicts(
        vault_resolved,
        title=clean_title,
        body=clean_prev,
        project=proj_slug,
        exclude_paths=[note.path],
    )
    notice = _build_notice("created", cat_norm, clean_prev, 1)
    return FrictionResult(
        action="created",
        path=note.path,
        superseded_path=superseded_new_path,
        title=note.title,
        tier=note.tier,
        category=cat_norm,
        prevention=clean_prev,
        recurrence=1,
        pinned=note.pinned,
        notice=notice,
        project=note.project,
        stack=list(note.stack),
        seen_in_projects=list(note.seen_in_projects),
        possible_conflicts=conflicts,
    )
