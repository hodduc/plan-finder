from __future__ import annotations

import os
import subprocess


def run_implementation(
    plan_markdown: str,
    worktree_path: str,
    model: str | None = None,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    """Invoke the Claude CLI to implement a plan in the given worktree.

    Returns the CompletedProcess with stdout/stderr captured.
    """
    prompt = (
        "You are implementing an improvement plan in a codebase.\n"
        f"IMPORTANT: Your working directory is {worktree_path}\n"
        "All file reads and edits MUST use absolute paths under this directory.\n"
        "Do NOT navigate to or modify files outside this directory.\n\n"
        "Read the plan below carefully and implement ALL the changes described.\n"
        "Make minimal, focused changes — only what the plan specifies.\n"
        "After implementing, verify your changes compile/make sense by reading the modified files.\n"
        "\n---\n\n"
        f"{plan_markdown}"
    )

    cmd = [
        "claude",
        "-p",
        prompt,
        "--allowedTools",
        "Edit,Write,Read,Glob,Grep,Bash",
        "--max-turns",
        "50",
        "--output-format",
        "json",
    ]
    if model:
        cmd.extend(["--model", model])

    env = os.environ.copy()
    env.setdefault("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))

    return subprocess.run(
        cmd,
        cwd=worktree_path,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
