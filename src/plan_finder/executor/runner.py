from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table

from ..display import LiveStatus, console, _flush_stdin
from .implementer import run_implementation
from .pr import create_pr, generate_pr_content, push_branch
from .worktree import create_worktree, remove_worktree


# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------

def _load_state(report_dir: Path) -> dict:
    state_file = report_dir / ".executor-state.json"
    if state_file.exists():
        return json.loads(state_file.read_text(encoding="utf-8"))
    else:
    return {"executed_plans": []}


def _save_state(report_dir: Path, state: dict) -> None:
    state_file = report_dir / ".executor-state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# Plan parsing
# ---------------------------------------------------------------------------

def _parse_title(filepath: Path) -> str:
    """Extract title from first '# ...' line in markdown."""
    for line in filepath.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
    return filepath.stem.replace("-", " ").replace("_", " ")


def _parse_metadata(filepath: Path) -> dict:
    """Extract category, priority, effort from the metadata line."""
    content = filepath.read_text(encoding="utf-8")
    meta: dict = {"category": "unknown", "priority": 5, "effort": "unknown"}

    m = re.search(r"Category:\s*(\S+)", content)
    if m:
        meta["category"] = m.group(1).rstrip("|").strip()

    m = re.search(r"Priority:\s*(\d+)", content)
    if m:
        meta["priority"] = int(m.group(1))

    m = re.search(r"Effort:\s*(\S+)", content)
    if m:
        meta["effort"] = m.group(1).rstrip("|").strip()

    return meta


def _already_executed(title: str, state: dict) -> bool:
    return any(ep["title"] == title for ep in state.get("executed_plans", []))


# ---------------------------------------------------------------------------
# Phase 1: Triage
# ---------------------------------------------------------------------------

def scan_plans(report_dir: Path, pending_only: bool) -> list[Path]:
    """Collect .md plan files, sorted by priority (lowest number first)."""
    files: list[Path] = []

    if pending_only:
        pending = report_dir / "pending"
        if pending.exists():
            files.extend(pending.glob("*.md"))
    else:
        # top-level approved plans only (exclude pending/)
        files.extend(report_dir.glob("*.md"))

    # Sort by priority (lower = higher priority)
    def _sort_key(p: Path) -> tuple[int, str]:
        meta = _parse_metadata(p)
        return (meta["priority"], p.name)

    files.sort(key=_sort_key)
    return files


def triage_interactive(
    plans: list[Path], state: dict
) -> list[Path]:
    """Display plans and let user select which to execute."""
    # Filter out already executed
    available = [(p, _parse_title(p), _parse_metadata(p)) for p in plans
                 if not _already_executed(_parse_title(p), state)]

    if not available:
        console.print("[yellow]No plans available to execute.[/yellow]")
        return []

    console.print(f"\n[bold]Found {len(available)} plan(s) available for execution:[/bold]\n")

    table = Table(show_header=True, header_style="bold")
    table.add_column("#", style="dim", width=4)
    table.add_column("Title")
    table.add_column("Category", width=14)
    table.add_column("Priority", width=8, justify="center")
    table.add_column("Effort", width=10)
    table.add_column("Source", width=8)

    for i, (fp, title, meta) in enumerate(available, 1):
        source = "pending" if "pending" in fp.parts else "approved"
        table.add_row(
            str(i),
            rich_escape(title),
            meta["category"],
            f"{meta['priority']}/5",
            meta["effort"],
            source,
        )

    console.print(table)
    console.print()

    _flush_stdin()
    selection = Prompt.ask(
        "[bold]Select plans to execute[/bold] [dim](e.g. 1-3,5 or 'all')[/dim]",
        default="all",
    )

    if selection.strip().lower() == "all":
        return [fp for fp, _, _ in available]

    selected: list[Path] = []
    for part in selection.split(","):
        part = part.strip()
        if "-" in part:
            try:
                start, end = part.split("-", 1)
                for idx in range(int(start), int(end) + 1):
                    if 1 <= idx <= len(available):
                        selected.append(available[idx - 1][0])
            except ValueError:
                pass
        else:
            try:
                idx = int(part)
                if 1 <= idx <= len(available):
                    selected.append(available[idx - 1][0])
            except ValueError:
                pass

    return selected


# ---------------------------------------------------------------------------
# Phase 2 & 3: Implement + Diff Review
# ---------------------------------------------------------------------------

def _get_diff(worktree_path: str) -> str:
    result = subprocess.run(
        ["git", "diff"], cwd=worktree_path, capture_output=True, text=True
    )
    return result.stdout


def _get_diff_stat(worktree_path: str) -> str:
    result = subprocess.run(
        ["git", "diff", "--stat"], cwd=worktree_path, capture_output=True, text=True
    )
    return result.stdout


def _commit_changes(worktree_path: str, title: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=worktree_path, check=True,
                    capture_output=True, text=True)
    subprocess.run(
        ["git", "commit", "-m", f"plan-executor: {title}"],
        cwd=worktree_path, check=True, capture_output=True, text=True,
    )


def implement_and_review(
    plan_path: Path,
    repo_path: str,
    base_branch: str,
    model: str | None,
    gate: str,
    dry_run: bool,
) -> dict | None:
    """Run implementation for one plan. Returns info dict or None if skipped."""
    title = _parse_title(plan_path)
    plan_content = plan_path.read_text(encoding="utf-8")
    console.print(f"\n[bold blue]{'='*60}[/bold blue]")
    console.print(f"[bold]Implementing:[/bold] {rich_escape(title)}")

    # Phase 2: Create worktree & implement
    try:
        wt_path, branch = create_worktree(repo_path, title, base_branch)
    except subprocess.CalledProcessError as e:
        console.print(f"[red]Failed to create worktree:[/red] {e.stderr or e}")
        return None

    console.print(f"  Worktree: [dim]{wt_path}[/dim]")
    console.print(f"  Branch:   [dim]{branch}[/dim]")

    try:
        return _run_implementation_loop(
            plan_content=plan_content,
            title=title,
            wt_path=wt_path,
            branch=branch,
            repo_path=repo_path,
            base_branch=base_branch,
            model=model,
            gate=gate,
            dry_run=dry_run,
        )
    except Exception as e:
        console.print(f"[red]Error during implementation:[/red] {e}")
        remove_worktree(repo_path, wt_path)
        return None


def _run_implementation_loop(
    *,
    plan_content: str,
    title: str,
    wt_path: str,
    branch: str,
    repo_path: str,
    base_branch: str,
    model: str | None,
    gate: str,
    dry_run: bool,
    extra_feedback: str = "",
) -> dict | None:
    """Core loop: implement → review → possibly retry."""
    prompt_content = plan_content
    if extra_feedback:
        prompt_content += f"\n\n---\nADDITIONAL FEEDBACK FROM REVIEWER:\n{extra_feedback}"

    console.print("\n[bold]Running Claude implementation...[/bold]")
    with LiveStatus() as status:
        status.update("Claude is implementing the plan...")
        try:
            result = run_implementation(prompt_content, wt_path, model)
        except subprocess.TimeoutExpired:
            console.print("[red]Implementation timed out (10 min limit).[/red]")
            remove_worktree(repo_path, wt_path)
            return None

    if result.returncode != 0:
        console.print(f"[red]Claude exited with code {result.returncode}[/red]")
        if result.stdout:
            console.print(f"[dim]stdout: {rich_escape(result.stdout[:500])}[/dim]")
        if result.stderr:
            console.print(f"[dim]stderr: {rich_escape(result.stderr[:500])}[/dim]")
        remove_worktree(repo_path, wt_path)
        return None

    console.print("[green]Implementation complete.[/green]")

    # Phase 3: Diff review
    diff = _get_diff(wt_path)
    diff_stat = _get_diff_stat(wt_path)

    if not diff.strip():
        console.print("[yellow]No changes were made. Skipping.[/yellow]")
        remove_worktree(repo_path, wt_path)
        return None

    console.print(f"\n[bold]Diff summary:[/bold]\n{diff_stat}")

    if gate in ("full",):
        console.print(Panel(
            Syntax(diff, "diff", theme="monokai", line_numbers=False, word_wrap=True),
            title="[bold]Changes[/bold]",
            border_style="cyan",
        ))

        _flush_stdin()
        action = Prompt.ask(
            "[bold]Action[/bold] [dim](a=approve, r=retry with feedback, s=skip)[/dim]",
            choices=["a", "r", "s"],
            default="a",
        )

        if action == "s":
            console.print("[dim]Skipped.[/dim]")
            remove_worktree(repo_path, wt_path)
            return None

        if action == "r":
            feedback = Prompt.ask("[bold]Feedback for retry[/bold]")
            # Reset worktree to clean state
            subprocess.run(["git", "checkout", "."], cwd=wt_path,
                           capture_output=True, text=True)
            subprocess.run(["git", "clean", "-fd"], cwd=wt_path,
                           capture_output=True, text=True)
            return _run_implementation_loop(
                plan_content=plan_content,
                title=title,
                wt_path=wt_path,
                branch=branch,
                repo_path=repo_path,
                base_branch=base_branch,
                model=model,
                gate=gate,
                dry_run=dry_run,
                extra_feedback=feedback,
            )

    # Capture diff before committing (git diff is empty after commit)
    pr_diff = diff

    # Commit changes
    _commit_changes(wt_path, title)

    # Phase 4: PR creation
    return _create_pr_phase(
        title=title,
        plan_content=plan_content,
        diff=pr_diff,
        wt_path=wt_path,
        branch=branch,
        repo_path=repo_path,
        base_branch=base_branch,
        model=model,
        gate=gate,
        dry_run=dry_run,
    )


# ---------------------------------------------------------------------------
# Phase 4: PR creation
# ---------------------------------------------------------------------------

def _create_pr_phase(
    *,
    title: str,
    plan_content: str,
    diff: str,
    wt_path: str,
    branch: str,
    repo_path: str,
    base_branch: str,
    model: str | None,
    gate: str,
    dry_run: bool,
) -> dict | None:
    draft = gate == "none"

    # Generate PR title + body with Claude
    console.print("\n[bold]Generating PR title and description...[/bold]")
    with LiveStatus() as status:
        status.update("Claude is writing PR description...")
        pr_title, pr_body = generate_pr_content(title, plan_content, diff, model=model)

    if gate in ("full", "pr-only"):
        while True:
            console.print(f"\n[bold]PR Title:[/bold] {rich_escape(pr_title)}")
            from rich.markdown import Markdown
            console.print(Panel(
                Markdown(pr_body),
                title="[bold]PR Body[/bold]",
                border_style="green",
            ))

            _flush_stdin()
            action = Prompt.ask(
                "[bold]Action[/bold] [dim](a=approve, e=edit title, r=regenerate with feedback, s=skip)[/dim]",
                choices=["a", "e", "r", "s"],
                default="a",
            )

            if action == "s":
                console.print("[dim]Skipped PR creation.[/dim]")
                remove_worktree(repo_path, wt_path)
                return None

            if action == "e":
                pr_title = Prompt.ask("[bold]New PR title[/bold]", default=pr_title)
                continue

            if action == "r":
                feedback = Prompt.ask("[bold]Feedback for PR description[/bold]")
                console.print("\n[bold]Regenerating PR title and description...[/bold]")
                with LiveStatus() as status:
                    status.update("Claude is rewriting PR description...")
                    pr_title, pr_body = generate_pr_content(
                        title, plan_content, diff, model=model, feedback=feedback,
                    )
                continue

            # action == "a"
            break

    if dry_run:
        console.print(f"\n[bold yellow][DRY RUN][/bold yellow] Would create PR: {rich_escape(pr_title)}")
        console.print(f"  Branch: {branch} → {base_branch}")
        remove_worktree(repo_path, wt_path)
        return {"title": title, "branch": branch, "pr_url": "(dry-run)", "dry_run": True}

    # Push and create PR
    try:
        console.print("\n[bold]Pushing branch...[/bold]")
        push_branch(wt_path, branch)

        console.print("[bold]Creating PR...[/bold]")
        pr_url = create_pr(wt_path, branch, pr_title, pr_body, base_branch, draft=draft)
        console.print(f"\n[bold green]PR created:[/bold green] {pr_url}")

        # Phase 5: Cleanup worktree
        remove_worktree(repo_path, wt_path)
        return {"title": title, "branch": branch, "pr_url": pr_url}

    except subprocess.CalledProcessError as e:
        console.print(f"[red]Failed to create PR:[/red] {e.stderr or e}")
        remove_worktree(repo_path, wt_path)
        return None


# ---------------------------------------------------------------------------
# Batch mode: multiple plans → single worktree → single PR
# ---------------------------------------------------------------------------

def _implement_single_in_worktree(
    plan_path: Path,
    wt_path: str,
    model: str | None,
    gate: str,
) -> bool:
    """Implement one plan in an existing worktree. Returns True if changes were made."""
    title = _parse_title(plan_path)
    plan_content = plan_path.read_text(encoding="utf-8")

    console.print(f"\n[bold blue]--- Plan: {rich_escape(title)} ---[/bold blue]")

    prompt_content = plan_content
    while True:
        console.print("[bold]Running Claude implementation...[/bold]")
        with LiveStatus() as status:
            status.update(f"Claude is implementing: {title}")
            try:
                result = run_implementation(prompt_content, wt_path, model)
            except subprocess.TimeoutExpired:
                console.print("[red]Implementation timed out.[/red]")
                return False

        if result.returncode != 0:
            console.print(f"[red]Claude exited with code {result.returncode}[/red]")
            if result.stdout:
                console.print(f"[dim]stdout: {rich_escape(result.stdout[:500])}[/dim]")
            if result.stderr:
                console.print(f"[dim]stderr: {rich_escape(result.stderr[:500])}[/dim]")
            return False

        diff = _get_diff(wt_path)
        diff_stat = _get_diff_stat(wt_path)

        if not diff.strip():
            console.print("[yellow]No changes were made for this plan.[/yellow]")
            return False

        console.print(f"\n[bold]Diff summary:[/bold]\n{diff_stat}")

        if gate == "full":
            console.print(Panel(
                Syntax(diff, "diff", theme="monokai", line_numbers=False, word_wrap=True),
                title=f"[bold]Changes: {rich_escape(title)}[/bold]",
                border_style="cyan",
            ))

            _flush_stdin()
            action = Prompt.ask(
                "[bold]Action[/bold] [dim](a=approve, r=retry with feedback, s=skip)[/dim]",
                choices=["a", "r", "s"],
                default="a",
            )

            if action == "s":
                # Revert changes for this plan
                subprocess.run(["git", "checkout", "."], cwd=wt_path,
                               capture_output=True, text=True)
                subprocess.run(["git", "clean", "-fd"], cwd=wt_path,
                               capture_output=True, text=True)
                return False

            if action == "r":
                # Revert and retry
                subprocess.run(["git", "checkout", "."], cwd=wt_path,
                               capture_output=True, text=True)
                subprocess.run(["git", "clean", "-fd"], cwd=wt_path,
                               capture_output=True, text=True)
                feedback = Prompt.ask("[bold]Feedback for retry[/bold]")
                prompt_content = plan_content + f"\n\n---\nADDITIONAL FEEDBACK FROM REVIEWER:\n{feedback}"
                continue

        # Commit this plan's changes
        _commit_changes(wt_path, title)
        console.print(f"[green]Committed changes for: {rich_escape(title)}[/green]")
        return True


def _run_batch(
    selected: list[Path],
    repo_path: str,
    base_branch: str,
    model: str | None,
    gate: str,
    dry_run: bool,
    state: dict,
    report_dir: Path,
) -> list[dict]:
    """Implement multiple plans in a single worktree and create one PR."""
    # Use combined name for branch
    combined_title = " + ".join(_parse_title(p) for p in selected)
    branch_label = f"batch-{len(selected)}-plans"

    try:
        wt_path, branch = create_worktree(repo_path, branch_label, base_branch)
    except subprocess.CalledProcessError as e:
        console.print(f"[red]Failed to create worktree:[/red] {e.stderr or e}")
        return []

    console.print(f"  Worktree: [dim]{wt_path}[/dim]")
    console.print(f"  Branch:   [dim]{branch}[/dim]")

    implemented_titles: list[str] = []
    combined_plan_content = ""

    for plan_path in selected:
        title = _parse_title(plan_path)
        success = _implement_single_in_worktree(plan_path, wt_path, model, gate)
        if success:
            implemented_titles.append(title)
            combined_plan_content += plan_path.read_text(encoding="utf-8") + "\n\n---\n\n"

    if not implemented_titles:
        console.print("[yellow]No plans were successfully implemented.[/yellow]")
        remove_worktree(repo_path, wt_path)
        return []

    # Get the full diff for PR body (all commits vs base)
    diff_result = subprocess.run(
        ["git", "diff", f"{base_branch}...HEAD"],
        cwd=wt_path, capture_output=True, text=True,
    )
    # Fallback: if base_branch ref fails, use git log diff
    full_diff = diff_result.stdout if diff_result.returncode == 0 else ""
    if not full_diff:
        diff_result = subprocess.run(
            ["git", "diff", "HEAD~" + str(len(implemented_titles)), "HEAD"],
            cwd=wt_path, capture_output=True, text=True,
        )
        full_diff = diff_result.stdout

    # Phase 4: PR creation for the batch
    console.print(f"\n[bold green]Implemented {len(implemented_titles)} plan(s) in batch.[/bold green]")
    for t in implemented_titles:
        console.print(f"  - {rich_escape(t)}")

    info = _create_pr_phase(
        title=combined_title,
        plan_content=combined_plan_content,
        diff=full_diff,
        wt_path=wt_path,
        branch=branch,
        repo_path=repo_path,
        base_branch=base_branch,
        model=model,
        gate=gate,
        dry_run=dry_run,
    )

    results: list[dict] = []
    if info:
        # Record each plan as executed
        for t in implemented_titles:
            entry = {"title": t, "branch": branch, "pr_url": info.get("pr_url", ""), "executed_at": datetime.now().isoformat()}
            state.setdefault("executed_plans", []).append(entry)
            results.append(entry)
        _save_state(report_dir, state)

    return results


# ---------------------------------------------------------------------------
# Main entry: run all selected plans
# ---------------------------------------------------------------------------

def run_executor(
    report_dir: Path,
    repo_path: str,
    gate: str,
    max_plans: int | None,
    model: str | None,
    base_branch: str,
    pending_only: bool,
    dry_run: bool,
) -> None:
    """Main executor loop: triage → implement → review → PR for each plan."""
    state = _load_state(report_dir)
    plans = scan_plans(report_dir, pending_only)

    if not plans:
        console.print("[yellow]No plan files found in report directory.[/yellow]")
        return

    # Phase 1: Triage
    if gate == "full":
        selected = triage_interactive(plans, state)
    else:
        # Auto-select: filter already executed, respect max
        selected = [p for p in plans if not _already_executed(_parse_title(p), state)]

    if not selected:
        console.print("[yellow]No plans selected.[/yellow]")
        return

    if max_plans:
        selected = selected[:max_plans]

    # Ask batch vs individual when multiple plans selected
    batch = False
    if len(selected) > 1 and gate == "full":
        _flush_stdin()
        batch_choice = Prompt.ask(
            f"[bold]{len(selected)}개 플랜이 선택됨.[/bold] 하나의 PR로 묶을까요?",
            choices=["y", "n"],
            default="y",
        )
        batch = batch_choice == "y"

    console.print(f"\n[bold green]Executing {len(selected)} plan(s){' (batch)' if batch else ''}.[/bold green]")

    if batch:
        results = _run_batch(selected, repo_path, base_branch, model, gate, dry_run, state, report_dir)
    else:
        results: list[dict] = []
        for plan_path in selected:
            info = implement_and_review(
                plan_path=plan_path,
                repo_path=repo_path,
                base_branch=base_branch,
                model=model,
                gate=gate,
                dry_run=dry_run,
            )
            if info:
                info["executed_at"] = datetime.now().isoformat()
                state.setdefault("executed_plans", []).append(info)
                _save_state(report_dir, state)
                results.append(info)

    # Summary
    console.print(f"\n[bold]{'='*60}[/bold]")
    console.print(f"[bold]Execution complete:[/bold] {len(results)}/{len(selected)} plans processed.")
    for r in results:
        pr_info = r.get("pr_url", "")
        console.print(f"  - {rich_escape(r['title'])} → {pr_info}")
