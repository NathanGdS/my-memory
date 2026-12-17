"""Git synchronization for ~/my-memory/ across machines (pull --rebase + reindex + push)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from my_memory.index import reindex_vault


@dataclass
class SyncResult:
    vault_dir: str
    committed_local: bool
    pulled: bool
    indexed_notes: int
    pushed: bool
    remote: str
    message: str


def _run_git(vault_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=vault_dir,
        capture_output=True,
        text=True,
        check=False,
    )


def sync_vault(
    vault_dir: Path,
    *,
    remote: str = "origin",
    auto_commit: bool = True,
) -> SyncResult:
    """Synchronize vault with a private Git remote: optional commit -> pull --rebase -> reindex -> push."""
    vault_resolved = vault_dir.resolve()
    if not (vault_resolved / ".git").exists():
        raise RuntimeError(
            f"Vault at '{vault_resolved}' is not a Git repository. Run `my-memory init` first."
        )

    rem_check = _run_git(vault_resolved, ["remote", "get-url", remote])
    if rem_check.returncode != 0:
        raise RuntimeError(
            f"Git remote '{remote}' is not configured in '{vault_resolved}'. "
            f"Add one with: git -C \"{vault_resolved}\" remote add {remote} <PRIVATE-REPO-URL>"
        )

    committed_local = False
    status = _run_git(vault_resolved, ["status", "--porcelain"])
    if status.returncode == 0 and status.stdout.strip():
        if not auto_commit:
            raise RuntimeError(
                "Uncommitted changes found in vault. Commit them first or run `my-memory sync` without --no-commit."
            )
        _run_git(vault_resolved, ["add", "-A"])
        c_res = _run_git(vault_resolved, ["commit", "-m", "chore(memory): sync local changes"])
        if c_res.returncode != 0:
            raise RuntimeError(f"Failed to commit local changes: {c_res.stderr.strip()}")
        committed_local = True

    # Determine current branch before pulling so untracked/new remotes work cleanly
    branch_res = _run_git(vault_resolved, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else "main"

    pull_res = _run_git(vault_resolved, ["pull", "--rebase", remote, branch])
    if pull_res.returncode != 0:
        # Handle brand-new empty remote gracefully
        err_lower = (pull_res.stderr or "").lower()
        if "no tracking information" in err_lower or "couldn't find remote ref" in err_lower:
            pulled = False
        else:
            raise RuntimeError(f"git pull --rebase failed: {pull_res.stderr.strip()}")
    else:
        pulled = True

    indexed = reindex_vault(vault_resolved)

    push_res = _run_git(vault_resolved, ["push", "-u", remote, branch])
    if push_res.returncode != 0:
        raise RuntimeError(f"git push failed: {push_res.stderr.strip()}")

    return SyncResult(
        vault_dir=str(vault_resolved),
        committed_local=committed_local,
        pulled=pulled,
        indexed_notes=indexed,
        pushed=True,
        remote=remote,
        message=f"Synced with '{remote}/{branch}' ({indexed} notes indexed).",
    )
