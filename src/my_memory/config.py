"""Configuration and path resolution for my-memory (zero hardcoded user paths)."""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAULT_DIR = "MY_MEMORY_DIR"
DEFAULT_VAULT_NAME = "my-memory"
INDEX_DIR_NAME = ".index"
INDEX_DB_NAME = "memory.sqlite"

DEFAULT_PROJECT = "_general"
DEFAULT_TTL_DAYS = 7
REINFORCE_EXTEND_DAYS = 7
PROMOTE_HITS_THRESHOLD = 3
SQLITE_BUSY_TIMEOUT_MS = 5000

VALID_TIERS = ("profile", "tech", "short", "long", "archive")
VALID_KINDS = ("note", "session", "decision", "gotcha", "rule", "profile", "friction")
VALID_STATUSES = ("active", "superseded", "revoked")

FRICTION_CATEGORIES = (
    "planning",
    "execution",
    "autonomy",
    "workflow",
    "tooling",
    "tech",
    "communication",
    "design",
    "other",
)
GLOBAL_DEFAULT_FRICTION_CATEGORIES = frozenset({"autonomy", "communication", "tooling"})
VALID_FRICTION_SCOPES = ("auto", "global", "project", "tech")
FRICTION_PROMOTE_PROJECTS_THRESHOLD = 2
FRICTION_MATCH_SIMILARITY_THRESHOLD = 0.60


def resolve_vault_dir(override: str | Path | None = None) -> Path:
    """Resolve the vault directory from explicit override, MY_MEMORY_DIR, or ~/my-memory."""
    if override is not None:
        return Path(override).expanduser().resolve()
    env_val = os.environ.get(ENV_VAULT_DIR)
    if env_val and env_val.strip():
        return Path(env_val.strip()).expanduser().resolve()
    return (Path.home() / DEFAULT_VAULT_NAME).resolve()


def index_db_path(vault_dir: Path) -> Path:
    """Return the path to the derived SQLite FTS5 index file."""
    return vault_dir / INDEX_DIR_NAME / INDEX_DB_NAME
