from __future__ import annotations

import re
import subprocess
from pathlib import Path


def sanitize_branch_name(title: str) -> str:
    """Convert a plan title to a safe git branch name component."""
    safe = title.lower().replace(" ", "-").replace("/", "-").replace("\\", "-")
    safe = re.sub(r"[^a-z0-9\-]", "", safe)
    safe = re.sub(r"-+", "-", safe).strip("-")
    return safe[:60] or "unnamed"


def _resolve_base_ref(repo_path: str, base_branch: str) -> str:
    """Return base_branch if it exists as a valid ref, otherwise HEAD."""
    result = subprocess.run(
        ["git", "rev-parse", "--verify", base_branch],
        cwd=repo_path,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return base_branch
    return "HEAD"


def create_worktree(repo_path: str, plan_title: str, base_branch: str) -> tuple[str, str]:
    """Create a git worktree for implementing a plan.

    Returns (worktree_path, branch_name).
    """
    safe_name = sanitize_branch_name(plan_title)
    branch = f"plan-executor/{safe_name}"
    wt_path = str(Path(repo_path) / ".plan-executor" / safe_name)
    ref = _resolve_base_ref(repo_path, base_branch)

    subprocess.run(
        ["git", "worktree", "add", "-b", branch, wt_path, ref],
        cwd=repo_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return wt_path, branch


def remove_worktree(repo_path: str, worktree_path: str) -> None:
    """Remove a git worktree and its branch."""
    subprocess.run(
        ["git", "worktree", "remove", worktree_path, "--force"],
        cwd=repo_path,
        capture_output=True,
        text=True,
    )
