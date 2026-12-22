"""Memory consolidation: promote hot short/ notes, archive expired ones, regenerate index.md, log, and commit."""

from __future__ import annotations

import datetime as dt
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from my_memory.config import DEFAULT_PROJECT, PROMOTE_HITS_THRESHOLD
from my_memory.index import reindex_vault
from my_memory.models import Note, parse_markdown_note, slugify, today_iso
from my_memory.vault import list_note_files

_PROFILE_TRIGGER_TAGS = {"perfil", "preferencia", "profile", "preference"}


@dataclass
class MoveAction:
    """Represents a file move/promotion/archival performed (or planned) by consolidate."""

    old_path: str
    new_path: str
    title: str
    reason: str


@dataclass
class ConsolidateResult:
    """Summary of a consolidation run."""

    dry_run: bool
    promoted_to_long: list[MoveAction] = field(default_factory=list)
    promoted_to_profile: list[MoveAction] = field(default_factory=list)
    archived: list[MoveAction] = field(default_factory=list)
    index_updated: bool = False
    indexed_notes: int = 0
    committed: bool = False
    commit_message: str | None = None


def _norm_tag(tag: str) -> str:
    ascii_tag = unicodedata.normalize("NFKD", tag).encode("ascii", "ignore").decode("ascii")
    return ascii_tag.strip().lstrip("#").lower()


def _has_profile_tag(note: Note) -> bool:
    return any(_norm_tag(t) in _PROFILE_TRIGGER_TAGS for t in note.tags)


def _unique_dest(target_dir: Path, filename: str) -> Path:
    stem = Path(filename).stem
    suffix = Path(filename).suffix or ".md"
    candidate = target_dir / f"{stem}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = target_dir / f"{stem}-{counter}{suffix}"
        counter += 1
    return candidate


def append_log_entries(vault_dir: Path, entries: list[str]) -> None:
    """Append chronological entries to vault/log.md."""
    if not entries:
        return
    log_path = vault_dir / "log.md"
    if not log_path.exists():
        log_path.write_text("# Memory Log\n\n", encoding="utf-8")
    existing = log_path.read_text(encoding="utf-8")
    if existing and not existing.endswith("\n"):
        existing += "\n"
    block = "\n".join(entries) + "\n"
    log_path.write_text(existing + block, encoding="utf-8")


def regenerate_index_md(vault_dir: Path, *, today: dt.date | None = None) -> Path:
    """Regenerate vault/index.md (Karpathy-style live catalog of the vault)."""
    vault_resolved = vault_dir.resolve()
    ref_date = (today or dt.date.today()).isoformat()
    files = list_note_files(vault_resolved)

    profile_notes: list[Note] = []
    tech_notes: list[Note] = []
    global_archived: list[Note] = []
    projects: dict[str, dict[str, list[Note]]] = {}

    for fpath in files:
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)
        if note.tier == "archive" and not note.project:
            global_archived.append(note)
        elif note.tier == "profile":
            profile_notes.append(note)
        elif note.tier == "tech":
            tech_notes.append(note)
        else:
            proj = note.project or DEFAULT_PROJECT
            buckets = projects.setdefault(proj, {"long": [], "short": [], "archive": []})
            buckets.setdefault(note.tier, []).append(note)

    # Also detect projects that only have a handoff.md
    projects_root = vault_resolved / "projects"
    if projects_root.is_dir():
        for child in sorted(projects_root.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                projects.setdefault(child.name, {"long": [], "short": [], "archive": []})

    lines: list[str] = [
        "# Memory Index",
        "",
        f"_Automatically updated on {ref_date}. Total notes: {len(files)}._",
        "",
        "## Profile (Global)",
        "",
    ]
    if profile_notes:
        for n in sorted(profile_notes, key=lambda x: x.path):
            tags = f" `{' '.join('#' + t for t in n.tags)}`" if n.tags else ""
            meta_bits = f" (`{n.category}`, x{n.recurrence})" if n.kind == "friction" else ""
            lines.append(f"- [{n.title}]({n.path}){meta_bits}{tags}")
    else:
        lines.append("_No profile notes yet._")

    if tech_notes:
        lines.extend(["", "## Tech Guardrails", ""])
        for n in sorted(tech_notes, key=lambda x: (-int(x.recurrence or 1), x.path)):
            stack_str = ", ".join(n.stack) if n.stack else "general"
            lines.append(f"- [{n.title}]({n.path}) (`tech/{stack_str}`, x{max(1, n.recurrence)})")

    if global_archived:
        lines.extend(["", "## Global Archive", "", f"- {len(global_archived)} archived global/tech note(s)"])

    lines.extend(["", "## Projects", ""])
    if not projects:
        lines.append("_No projects registered yet._")
    else:
        for proj in sorted(projects.keys()):
            buckets = projects[proj]
            lines.append(f"### `{proj}`")
            lines.append("")

            handoff_path = vault_resolved / "projects" / proj / "handoff.md"
            if handoff_path.is_file():
                h_text = handoff_path.read_text(encoding="utf-8")
                status = "open" if "status: open" in h_text else "claimed"
                lines.append(f"- **Handoff ({status}):** [projects/{proj}/handoff.md](projects/{proj}/handoff.md)")

            long_notes = sorted(buckets.get("long", []), key=lambda x: (-int(x.pinned), -x.hits, x.path))
            if long_notes:
                lines.append("- **Long-term:**")
                for n in long_notes:
                    pin = " [pinned]" if n.pinned else ""
                    lines.append(f"  - [{n.title}]({n.path}) (`{n.kind}`, hits={n.hits}{pin})")

            short_notes = sorted(buckets.get("short", []), key=lambda x: (-x.hits, x.expires_at or "9999"))
            if short_notes:
                lines.append("- **Short-term (active):**")
                for n in short_notes:
                    exp = f", exp={n.expires_at}" if n.expires_at else ""
                    lines.append(f"  - [{n.title}]({n.path}) (`{n.kind}`, hits={n.hits}{exp})")

            arch_count = len(buckets.get("archive", []))
            if arch_count:
                lines.append(f"- **Archive:** {arch_count} archived note(s)")

            lines.append("")

    index_path = vault_resolved / "index.md"
    index_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return index_path


def _try_git_commit(vault_dir: Path, message: str) -> bool:
    """Stage all vault changes and commit if vault_dir is a git repo with changes."""
    if not (vault_dir / ".git").exists():
        return False
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=vault_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if status.returncode != 0 or not status.stdout.strip():
            return False

        add_res = subprocess.run(
            ["git", "add", "-A"],
            cwd=vault_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if add_res.returncode != 0:
            return False

        commit_res = subprocess.run(
            ["git", "commit", "-m", message],
            cwd=vault_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        return commit_res.returncode == 0
    except FileNotFoundError:
        return False


def consolidate_vault(
    vault_dir: Path,
    *,
    project: str | None = None,
    dry_run: bool = False,
    auto_commit: bool = True,
    promote_threshold: int = PROMOTE_HITS_THRESHOLD,
    today: dt.date | None = None,
) -> ConsolidateResult:
    """Promote hot short/ notes to long/ or profile/, archive expired short/ notes, update index & git."""
    vault_resolved = vault_dir.resolve()
    ref_date = today or dt.date.today()
    today_str = ref_date.isoformat()
    proj_filter = slugify(project, max_len=48) if project else None

    result = ConsolidateResult(dry_run=dry_run)
    log_entries: list[str] = []

    for fpath in list_note_files(vault_resolved):
        rel_posix = fpath.relative_to(vault_resolved).as_posix()
        note = parse_markdown_note(fpath.read_text(encoding="utf-8"), rel_posix)

        if note.tier != "short":
            continue
        if fpath.name == "recent-activity.md":
            continue
        if proj_filter and note.project != proj_filter:
            continue

        is_profile_candidate = _has_profile_tag(note) and (
            note.hits >= promote_threshold or note.kind in ("rule", "profile") or note.pinned
        )
        is_long_candidate = (not is_profile_candidate) and (
            note.hits >= promote_threshold or note.kind in ("decision", "rule")
        )
        is_expired = (
            (not is_profile_candidate)
            and (not is_long_candidate)
            and (not note.pinned)
            and bool(note.expires_at)
            and (str(note.expires_at)[:10] < today_str)
        )

        if is_profile_candidate:
            dest_dir = vault_resolved / "profile"
            dest_name = f"{slugify(note.title)}.md"
            dest_path = _unique_dest(dest_dir, dest_name) if not dry_run else (dest_dir / dest_name)
            new_rel = dest_path.relative_to(vault_resolved).as_posix()
            reason = f"tag #perfil + hits={note.hits}"
            result.promoted_to_profile.append(MoveAction(rel_posix, new_rel, note.title, reason))
            if not dry_run:
                dest_dir.mkdir(parents=True, exist_ok=True)
                note.tier = "profile"
                note.kind = "profile"
                note.project = None
                note.pinned = True
                note.expires_at = None
                note.path = new_rel
                dest_path.write_text(note.to_markdown(), encoding="utf-8")
                fpath.unlink()
                log_entries.append(f"## [{today_str}] promote-profile | {note.title} (`{rel_posix}` -> `{new_rel}`)")

        elif is_long_candidate:
            proj = note.project or DEFAULT_PROJECT
            if note.kind == "decision":
                dest_dir = vault_resolved / "projects" / proj / "long" / "decisions"
            elif note.kind == "gotcha":
                dest_dir = vault_resolved / "projects" / proj / "long" / "gotchas"
            else:
                dest_dir = vault_resolved / "projects" / proj / "long"
            dest_name = f"{slugify(note.title)}.md"
            dest_path = _unique_dest(dest_dir, dest_name) if not dry_run else (dest_dir / dest_name)
            new_rel = dest_path.relative_to(vault_resolved).as_posix()
            reason = f"hits={note.hits}" if note.hits >= promote_threshold else f"kind={note.kind}"
            result.promoted_to_long.append(MoveAction(rel_posix, new_rel, note.title, reason))
            if not dry_run:
                dest_dir.mkdir(parents=True, exist_ok=True)
                note.tier = "long"
                note.expires_at = None
                note.path = new_rel
                dest_path.write_text(note.to_markdown(), encoding="utf-8")
                fpath.unlink()
                log_entries.append(f"## [{today_str}] promote | {note.title} (`{rel_posix}` -> `{new_rel}`)")

        elif is_expired:
            proj = note.project or DEFAULT_PROJECT
            dest_dir = vault_resolved / "projects" / proj / "archive"
            dest_path = _unique_dest(dest_dir, fpath.name) if not dry_run else (dest_dir / fpath.name)
            new_rel = dest_path.relative_to(vault_resolved).as_posix()
            reason = f"expired {note.expires_at}"
            result.archived.append(MoveAction(rel_posix, new_rel, note.title, reason))
            if not dry_run:
                dest_dir.mkdir(parents=True, exist_ok=True)
                note.tier = "archive"
                note.path = new_rel
                dest_path.write_text(note.to_markdown(), encoding="utf-8")
                fpath.unlink()
                log_entries.append(f"## [{today_str}] archive | {note.title} (`{rel_posix}` -> `{new_rel}`)")

    if not dry_run:
        append_log_entries(vault_resolved, log_entries)
        regenerate_index_md(vault_resolved, today=ref_date)
        result.index_updated = True
        result.indexed_notes = reindex_vault(vault_resolved)

        if auto_commit:
            summary_parts = []
            if result.promoted_to_long:
                summary_parts.append(f"+{len(result.promoted_to_long)} long")
            if result.promoted_to_profile:
                summary_parts.append(f"+{len(result.promoted_to_profile)} profile")
            if result.archived:
                summary_parts.append(f"{len(result.archived)} archived")
            detail = ", ".join(summary_parts) if summary_parts else "index refresh"
            msg = f"chore(memory): consolidate ({detail})"
            if _try_git_commit(vault_resolved, msg):
                result.committed = True
                result.commit_message = msg

    return result
