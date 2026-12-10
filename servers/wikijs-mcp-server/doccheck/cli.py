"""Command line: `doc-check plan` shows the work, `doc-check run` does it."""

from __future__ import annotations

import argparse
import os
import signal
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from tools.client import WikiJsClient, WikiJsError
from tools.config import load_credentials, load_site_id
from tools.private_files import make_private_dir
from tools.validation import validate_source_repo

from doccheck import checker, claude_run, lock, planner

REPORT_ROOT = Path.home() / ".wikijs-plugin" / "reports"


def lock_file() -> Path:
    """The run lock, next to the reports. Read from REPORT_ROOT on each call."""
    return REPORT_ROOT / "run.lock"


ROOT_VARIABLE = "DOC_CHECK_PROJECTS_ROOT"
# A usage limit or an expired login fails every project; a single broken project does not.
MAX_CONSECUTIVE_FAILURES = 3
_ERRORS = (RuntimeError, WikiJsError, ValueError, OSError, sqlite3.Error)


def make_client() -> WikiJsClient:
    api_url, api_token = load_credentials()
    return WikiJsClient(api_url, api_token, site_id=load_site_id())


def _project_name(value: str) -> str:
    try:
        return validate_source_repo(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="doc-check", description="Check wiki pages against the source code.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("plan", "list what needs a check"), ("run", "check and record verified pages")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument(
            "--project", action="append", type=_project_name, help="source repository name, repeatable"
        )
        command.add_argument(
            "--projects-root", type=Path, help=f"folder with the checkouts (default: ${ROOT_VARIABLE} or ~/projekte)"
        )
        command.add_argument("--no-fetch", action="store_true", help="do not run git fetch in the checkouts")
    defaults = claude_run.Settings()
    run = commands.choices["run"]
    run.add_argument("--all", action="store_true", help="check every project that needs it")
    run.add_argument("--model", default=defaults.model)
    run.add_argument("--effort", default=defaults.effort, choices=claude_run.EFFORTS)
    run.add_argument("--timeout", type=int, default=defaults.timeout, help="seconds per claude call")
    run.add_argument("--recheck", action="store_true", help="also check pages an earlier run already answered")
    options = parser.parse_args(argv)
    if options.command == "run" and not (options.all or options.project):
        parser.error("run needs --project NAME or --all")
    return options


def _projects_root(given: Path | None) -> Path:
    """Call after make_client(), which loads the plugin's .env file."""
    root = (given or Path(os.environ.get(ROOT_VARIABLE) or Path.home() / "projekte")).expanduser()
    if not root.is_dir():
        raise RuntimeError(f"projects folder {root} does not exist; pass --projects-root or set {ROOT_VARIABLE}")
    return root


def _blocked(project: planner.ProjectPlan) -> str:
    reasons = Counter(page.reason for page in project.pages if page.state == "blocked")
    return ", ".join(f"{count}x {reason}" for reason, count in sorted(reasons.items()))


def _print_plan(plan: planner.Plan) -> None:
    totals: Counter[str] = Counter()
    for project in plan.projects:
        states = Counter(page.state for page in project.pages)
        totals.update(states)
        notes = "; ".join(n for n in (project.note, project.target.note if project.target else "") if n)
        if states["check"] or states["blocked"] or notes:
            target = project.target.name if project.target else "-"
            reasons = Counter(page.reason for page in project.pages if page.state != "current")
            detail = ", ".join(f"{count}x {reason}" for reason, count in sorted(reasons.items())) or "current"
            print(f"{project.repo} [{target}]: {detail}" + (f" ({notes})" if notes else ""))
    if plan.unmapped:
        print("\nPages without history, never checked:")
        for path, locale in plan.unmapped:
            print(f"  {path} ({locale})")
    print(
        f"\nProjects: {len(plan.projects)} | pages to check: {totals['check']} | current: {totals['current']}"
        f" | blocked: {totals['blocked']} | without history: {len(plan.unmapped)}"
    )


def _summary(plan: planner.Plan, outcomes: list[str], unfinished: dict[str, str]) -> str:
    """Everything a run covered and everything it did not."""
    lines = ["# doc-check", "", "## Geprüfte Projekte", "", *(outcomes or ["Keine."]), "", "## Nicht geprüft", ""]
    skipped = [f"- {repo}: {reason}" for repo, reason in unfinished.items()]
    skipped += [f"- {project.repo}: {_blocked(project)}" for project in plan.projects if _blocked(project)]
    lines += skipped or ["Kein Projekt blockiert oder ausgelassen."]
    lines += ["", "## Seiten ohne Verlauf", ""]
    lines += [f"- `{path}` ({locale})" for path, locale in plan.unmapped] or ["Keine."]
    return "\n".join(lines) + "\n"


@contextmanager
def _terminate_like_interrupt() -> Iterator[None]:
    """A termination must stop the running claude call and still write the report."""

    def handler(_signal: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run(options: argparse.Namespace, client: Any, plan: planner.Plan) -> int:
    settings = claude_run.Settings(model=options.model, effort=options.effort, timeout=options.timeout)
    ask = partial(claude_run.ask, settings=settings)
    work = [project for project in plan.projects if project.to_check]
    report_dir = REPORT_ROOT / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    failed = bool(options.project) and any(_blocked(project) for project in plan.projects)
    outcomes: list[str] = []
    unfinished = {project.repo: "nicht begonnen" for project in work}
    make_private_dir(REPORT_ROOT)
    consecutive = 0
    print(f"{len(work)} project(s) to check, reports in {report_dir}")
    for project in plan.projects:
        if project.note:
            print(f"Note {project.repo}: {project.note}")
        if blocked := _blocked(project):
            print(f"Not checked {project.repo}: {blocked}")
    if plan.unmapped:
        print(f"Not checked: {len(plan.unmapped)} page(s) without history, listed in summary.md")
    try:
        for number, project in enumerate(work, start=1):
            print(f"[{number}/{len(work)}] {project.repo}: {len(project.to_check)} page(s)", flush=True)
            unfinished[project.repo] = "unterbrochen"
            try:
                result = checker.check_project(
                    project, client, ask, report_dir, settings=settings, recheck=options.recheck
                )
                error = checker.one_line(result.error)
            except _ERRORS as failure:
                result, error = None, checker.one_line(failure)
            del unfinished[project.repo]
            if result:
                confirmed = sum(f.get("status") == "confirmed" for f in result.findings)
                still_open = len(project.to_check) - len(result.marked) - len(result.unconfirmed)
                line = (
                    f"verified: {len(result.marked)} | still open: {still_open}"
                    f" | to confirm: {len(result.unconfirmed)}"
                    f" | findings: {len(result.findings)} ({confirmed} confirmed)"
                )
                print(f"    {line} | report: {result.report}", flush=True)
                outcomes.append(f"- {project.repo}: {line}" + (f" | Fehler: {error}" if error else ""))
            else:
                outcomes.append(f"- {project.repo}: Fehler: {error}")
            consecutive = consecutive + 1 if error else 0
            if error:
                failed = True
                print(f"Failed {project.repo}: {error}", file=sys.stderr)
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                print(f"Stopped after {consecutive} failed projects in a row.", file=sys.stderr)
                break
    finally:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "summary.md").write_text(_summary(plan, outcomes, unfinished), encoding="utf-8")
    if failed:
        print("Answers already received are kept; a new run continues from there.", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    options = _arguments(argv)
    if options.command == "plan":
        return _execute(options)
    try:
        # Held from before the plan: another run must not change what it is based on.
        with lock.single_run(lock_file()):
            return _execute(options)
    except (lock.RunActive, lock.LockFailed) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


def _execute(options: argparse.Namespace) -> int:
    try:
        client = make_client()
        root = _projects_root(options.projects_root)
        if options.command == "run":
            claude_run.preflight()
        plan = planner.build_plan(
            planner.list_all_pages(client), root, client=client, fetch=not options.no_fetch, only=options.project
        )
    except _ERRORS as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    unknown = set(options.project or []) - {project.repo for project in plan.projects}
    if unknown:
        print(f"Error: no wiki pages for project(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    if options.command == "plan":
        _print_plan(plan)
        return 0
    try:
        with _terminate_like_interrupt():
            return _run(options, client, plan)
    except KeyboardInterrupt:
        print("Interrupted. Answers already received are kept; a new run continues from there.", file=sys.stderr)
        return 130
