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

VALID_TIERS = ("profile", "short", "long", "archive")
VALID_KINDS = ("note", "session", "decision", "gotcha", "rule", "profile")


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
