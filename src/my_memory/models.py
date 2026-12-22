"""Note data model and YAML frontmatter parser/serializer."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from my_memory.config import DEFAULT_PROJECT, VALID_STATUSES, VALID_TIERS

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)


@dataclass
class Note:
    """Represents a single Markdown memory note."""

    path: str  # POSIX relative path inside the vault
    id: str
    title: str
    tier: str  # profile | tech | short | long | archive
    kind: str  # note | session | decision | gotcha | rule | profile | friction
    project: str | None = None
    tags: list[str] = field(default_factory=list)
    created_at: str = ""
    last_accessed: str = ""
    expires_at: str | None = None
    hits: int = 0
    pinned: bool = False
    supersedes: str | None = None
    status: str = "active"  # active | superseded | revoked
    superseded_by: str | None = None
    revoked_reason: str | None = None
    revoked_at: str | None = None
    category: str | None = None
    prevention: str | None = None
    recurrence: int = 0
    stack: list[str] = field(default_factory=list)
    seen_in_projects: list[str] = field(default_factory=list)
    body: str = ""

    def to_markdown(self) -> str:
        """Serialize the note back to Markdown with YAML frontmatter."""
        meta: dict[str, Any] = {
            "id": self.id,
            "tier": self.tier,
            "kind": self.kind,
        }
        if self.project:
            meta["project"] = self.project
        if self.category:
            meta["category"] = self.category
        if self.prevention:
            meta["prevention"] = self.prevention
        if self.recurrence or self.kind == "friction":
            meta["recurrence"] = int(self.recurrence or 1)
        if self.stack or self.kind == "friction":
            meta["stack"] = list(self.stack)
        if self.seen_in_projects or self.kind == "friction":
            meta["seen_in_projects"] = list(self.seen_in_projects)
        meta["tags"] = list(self.tags)
        meta["created_at"] = self.created_at
        meta["last_accessed"] = self.last_accessed
        meta["expires_at"] = self.expires_at
        meta["hits"] = int(self.hits)
        meta["pinned"] = bool(self.pinned)
        meta["supersedes"] = self.supersedes
        if self.status and self.status != "active":
            meta["status"] = self.status
        if self.superseded_by:
            meta["superseded_by"] = self.superseded_by
        if self.revoked_reason:
            meta["revoked_reason"] = self.revoked_reason
        if self.revoked_at:
            meta["revoked_at"] = self.revoked_at

        yaml_block = yaml.safe_dump(
            meta,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ).strip()

        content = self.body.lstrip("\r\n")
        if not content.startswith("# "):
            content = f"# {self.title}\n\n{content}" if content else f"# {self.title}\n"
        if not content.endswith("\n"):
            content += "\n"
        return f"---\n{yaml_block}\n---\n\n{content}"


def today_iso() -> str:
    return dt.date.today().isoformat()


def add_days_iso(base_date: str | dt.date | None, days: int) -> str:
    if isinstance(base_date, dt.date):
        d = base_date
    elif isinstance(base_date, str) and base_date:
        d = dt.date.fromisoformat(base_date[:10])
    else:
        d = dt.date.today()
    return (d + dt.timedelta(days=days)).isoformat()


def parse_ttl_days(ttl: str | int | None, default: int = 7) -> int:
    """Parse a TTL string like '7d', '14', or an int into a positive integer number of days."""
    if ttl is None:
        return default
    if isinstance(ttl, int):
        if ttl < 1:
            raise ValueError("TTL must be >= 1 day")
        return ttl
    raw = str(ttl).strip().lower()
    if raw.endswith("d"):
        raw = raw[:-1].strip()
    days = int(raw)
    if days < 1:
        raise ValueError("TTL must be >= 1 day")
    return days


def slugify(text: str, max_len: int = 64) -> str:
    """Convert a title into a clean ASCII filename slug."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug:
        slug = "note"
    return slug[:max_len].rstrip("-") or "note"


def _coerce_date_str(value: Any, fallback: str | None = None) -> str | None:
    if value is None or value == "":
        return fallback
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value).strip()


def _coerce_tags(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [t.strip().lstrip("#") for t in value.split(",") if t.strip()]
    if isinstance(value, list):
        return [str(t).strip().lstrip("#") for t in value if str(t).strip()]
    return [str(value).strip().lstrip("#")]


def infer_location_metadata(rel_posix: str) -> tuple[str, str | None]:
    """Infer (tier, project) from a note's vault-relative POSIX path."""
    parts = rel_posix.split("/")
    if not parts:
        return "short", DEFAULT_PROJECT
    if parts[0] == "profile":
        return "profile", None
    if parts[0] == "tech":
        return "tech", None
    if parts[0] == "archive":
        return "archive", None
    if parts[0] == "projects" and len(parts) >= 3:
        project = parts[1]
        bucket = parts[2]
        if bucket in VALID_TIERS:
            return bucket, project
        return "short", project
    return "short", DEFAULT_PROJECT


def parse_markdown_note(raw_text: str, rel_posix: str) -> Note:
    """Parse raw Markdown (with optional YAML frontmatter) into a Note object."""
    meta: dict[str, Any] = {}
    body = raw_text

    match = _FRONTMATTER_RE.match(raw_text)
    if match:
        yaml_raw = match.group(1)
        loaded = yaml.safe_load(yaml_raw)
        if isinstance(loaded, dict):
            meta = loaded
        body = raw_text[match.end() :].lstrip("\r\n")

    inferred_tier, inferred_project = infer_location_metadata(rel_posix)
    tier = str(meta.get("tier") or inferred_tier).strip().lower()
    if tier not in VALID_TIERS:
        tier = inferred_tier

    project = meta.get("project")
    if project is not None:
        project = str(project).strip() or None
    elif tier not in ("profile", "tech"):
        project = inferred_project

    stem = Path(rel_posix).stem
    heading_match = _HEADING_RE.search(body)
    title = (
        str(meta.get("title")).strip()
        if meta.get("title")
        else (heading_match.group(1).strip() if heading_match else stem.replace("-", " ").title())
    )

    today = today_iso()
    created_at = _coerce_date_str(meta.get("created_at"), fallback=today) or today
    last_accessed = _coerce_date_str(meta.get("last_accessed"), fallback=created_at) or created_at
    pinned = bool(meta.get("pinned", tier == "profile"))
    expires_at = _coerce_date_str(meta.get("expires_at"), fallback=None)
    if tier in ("long", "profile", "tech") or pinned:
        expires_at = None

    default_kind = "profile" if tier == "profile" else ("friction" if tier == "tech" else "note")
    kind = str(meta.get("kind") or default_kind).strip().lower()

    try:
        hits = int(meta.get("hits", 0) or 0)
    except (TypeError, ValueError):
        hits = 0

    supersedes = meta.get("supersedes")
    if supersedes is not None:
        supersedes = str(supersedes).strip() or None

    raw_status = meta.get("status")
    status = str(raw_status).strip().lower() if raw_status is not None else "active"
    if status not in VALID_STATUSES:
        status = "active"

    superseded_by = meta.get("superseded_by")
    if superseded_by is not None:
        superseded_by = str(superseded_by).strip() or None

    revoked_reason = meta.get("revoked_reason")
    if revoked_reason is not None:
        revoked_reason = str(revoked_reason).strip() or None

    revoked_at = _coerce_date_str(meta.get("revoked_at"), fallback=None)

    raw_cat = meta.get("category")
    category = str(raw_cat).strip().lower() or None if raw_cat is not None else None

    raw_prev = meta.get("prevention")
    prevention = str(raw_prev).strip() or None if raw_prev is not None else None

    try:
        recurrence = int(meta.get("recurrence", 1 if kind == "friction" else 0) or 0)
    except (TypeError, ValueError):
        recurrence = 1 if kind == "friction" else 0

    stack = [t.lower() for t in _coerce_tags(meta.get("stack"))]
    seen_in_projects = [slugify(p, max_len=48) for p in _coerce_tags(meta.get("seen_in_projects"))]

    note_id = str(meta.get("id") or stem).strip()
    tags = _coerce_tags(meta.get("tags"))

    return Note(
        path=rel_posix,
        id=note_id,
        title=title,
        tier=tier,
        kind=kind,
        project=project,
        tags=tags,
        created_at=created_at,
        last_accessed=last_accessed,
        expires_at=expires_at,
        hits=hits,
        pinned=pinned,
        supersedes=supersedes,
        status=status,
        superseded_by=superseded_by,
        revoked_reason=revoked_reason,
        revoked_at=revoked_at,
        category=category,
        prevention=prevention,
        recurrence=recurrence,
        stack=stack,
        seen_in_projects=seen_in_projects,
        body=body,
    )
