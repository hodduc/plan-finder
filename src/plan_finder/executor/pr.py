from __future__ import annotations

import os
import subprocess


_PR_FOOTER = (
    "\n\n---\n"
    "*이 PR은 [plan-finder](https://github.com/kajebiii/plan-finder)가 발견한 개선 사항을 "
    "Claude가 자동으로 구현하여 생성되었습니다.*"
)


def generate_pr_content(
    plan_title: str,
    plan_content: str,
    diff: str,
    model: str | None = None,
    feedback: str = "",
) -> tuple[str, str]:
    """Use Claude CLI to generate a PR title and body.

    Returns (pr_title, pr_body).
    """
    prompt = (
        "You are writing a GitHub PR title and description.\n\n"
        "First line: PR title only. Very short (under 50 chars), in Korean (한국어).\n"
        "Do NOT prefix with 'PR:' or similar. Just the title.\n\n"
        "Then a blank line, followed by the PR body in Korean (한국어).\n"
        "Focus on: (1) what problem existed, (2) how this PR solves it.\n"
        "Do NOT list implementation details or individual file changes.\n\n"
        "Body structure:\n"
        "## 요약\n"
        "문제점과 해결 방법을 1-3 bullet points로.\n\n"
        "## 변경 사항\n"
        "핵심 변경 내용만 간결하게.\n\n"
        "Keep it short and reviewer-friendly.\n"
    )
    if feedback:
        prompt += f"\nAdditional instructions from the author:\n{feedback}\n"

    prompt += f"\n---\n\n### Plan: {plan_title}\n\n{plan_content}\n\n### Diff:\n```\n{diff[:8000]}\n```"

    cmd = ["claude", "-p", prompt, "--output-format", "text"]
    if model:
        cmd.extend(["--model", model])

    env = os.environ.copy()
    env.setdefault("CLAUDE_CONFIG_DIR", os.path.expanduser("~/.claude"))

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, env=env,
        )
        if result.returncode == 0 and result.stdout.strip():
            return _parse_title_and_body(result.stdout.strip())
    except subprocess.TimeoutExpired:
        pass

    # Fallback
    return plan_title, f"## 요약\n\n개선 계획 구현: **{plan_title}**\n{_PR_FOOTER}"


def _parse_title_and_body(text: str) -> tuple[str, str]:
    """Split Claude's output into (title, body). First line = title, rest = body."""
    lines = text.split("\n", 1)
    title = lines[0].strip()
    body = lines[1].strip() if len(lines) > 1 else ""
    body += _PR_FOOTER
    return title, body


def push_branch(worktree_path: str, branch: str) -> None:
    """Push the branch to origin."""
    subprocess.run(
        ["git", "push", "-u", "origin", branch],
        cwd=worktree_path,
        check=True,
        capture_output=True,
        text=True,
    )


def create_pr(
    worktree_path: str,
    branch: str,
    title: str,
    body: str,
    base: str,
    draft: bool = False,
) -> str:
    """Create a GitHub PR. Returns the PR URL."""
    cmd = [
        "gh", "pr", "create",
        "--title", title,
        "--body", body,
        "--base", base,
        "--head", branch,
    ]
    if draft:
        cmd.append("--draft")

    result = subprocess.run(
        cmd,
        cwd=worktree_path,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()
