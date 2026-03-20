from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer
from typing_extensions import Annotated

app = typer.Typer(
    name="plan-executor",
    help="Execute plan-finder improvement plans via Claude CLI and create PRs.",
    no_args_is_help=False,
)


@app.command()
def main(
    report_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--report-dir",
            "-d",
            help="Plan directory. Default: ~/claude-reports/{project}",
        ),
    ] = None,
    repo: Annotated[
        Optional[Path],
        typer.Option(
            "--repo",
            "-r",
            help="Target repo to modify. Default: cwd.",
        ),
    ] = None,
    gate: Annotated[
        str,
        typer.Option(
            "--gate",
            help="Gate level: full, pr-only, none.",
        ),
    ] = "full",
    max_plans: Annotated[
        Optional[int],
        typer.Option(
            "--max",
            help="Max plans to execute.",
        ),
    ] = None,
    model: Annotated[
        Optional[str],
        typer.Option(
            "--model",
            help="Claude model for implementation.",
        ),
    ] = None,
    base_branch: Annotated[
        str,
        typer.Option(
            "--base-branch",
            help="Base branch for PRs.",
        ),
    ] = "main",
    pending: Annotated[
        bool,
        typer.Option(
            "--pending",
            help="Only look at pending/ plans.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Do everything except push and create PR.",
        ),
    ] = False,
) -> None:
    """Execute plan-finder improvement plans automatically.

    Reads plan markdown files, drives Claude Code CLI to implement changes
    in isolated git worktrees, and creates pull requests.
    """
    from ..display import console
    from .runner import run_executor

    if gate not in ("full", "pr-only", "none"):
        console.print(f"[red]Invalid --gate value: {gate}. Use full, pr-only, or none.[/red]")
        raise typer.Exit(1)

    cwd = os.getcwd()
    repo_path = str(repo) if repo else cwd
    project_name = Path(repo_path).name

    effective_report_dir = report_dir or (
        Path.home() / "claude-reports" / project_name
    )

    if not effective_report_dir.exists():
        console.print(
            f"[red]Report directory does not exist:[/red] {effective_report_dir}"
        )
        raise typer.Exit(1)

    run_executor(
        report_dir=effective_report_dir,
        repo_path=repo_path,
        gate=gate,
        max_plans=max_plans,
        model=model,
        base_branch=base_branch,
        pending_only=pending,
        dry_run=dry_run,
    )


if __name__ == "__main__":
    app()
