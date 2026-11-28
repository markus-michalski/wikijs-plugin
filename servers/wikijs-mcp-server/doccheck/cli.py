"""Command line: `doc-check plan` shows the work, `doc-check run` does it."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path

from tools.client import WikiJsClient, WikiJsError
from tools.config import load_credentials, load_site_id

from doccheck import checker, claude_run, planner

REPORT_ROOT = Path.home() / ".wikijs-plugin" / "reports"


def make_client() -> WikiJsClient:
    api_url, api_token = load_credentials()
    return WikiJsClient(api_url, api_token, site_id=load_site_id())


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="doc-check", description="Check wiki pages against the source code.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("plan", "list what needs a check"), ("run", "check and record verified pages")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--project", action="append", help="source repository name, repeatable")
        command.add_argument("--projects-root", type=Path, default=Path.home() / "projekte")
        command.add_argument("--no-fetch", action="store_true", help="do not run git fetch in the checkouts")
    run = commands.choices["run"]
    run.add_argument("--all", action="store_true", help="check every project that needs it")
    run.add_argument("--model", default=claude_run.Settings.model)
    run.add_argument("--effort", default=claude_run.Settings.effort)
    options = parser.parse_args(argv)
    if options.command == "run" and not (options.all or options.project):
        parser.error("run needs --project NAME or --all")
    return options


def _print_plan(plan: planner.Plan) -> None:
    totals: Counter[str] = Counter()
    for project in plan.projects:
        states = Counter(page.state for page in project.pages)
        totals.update(states)
        if states["check"] or states["blocked"]:
            target = project.target.name if project.target else "-"
            reasons = Counter(page.reason for page in project.pages if page.state != "current")
            detail = ", ".join(f"{count}x {reason}" for reason, count in sorted(reasons.items()))
            extra = "; ".join(n for n in (project.note, project.target.note if project.target else "") if n)
            print(f"{project.repo} [{target}]: {detail}" + (f" ({extra})" if extra else ""))
    print(
        f"\nProjects: {len(plan.projects)} | pages to check: {totals['check']} | current: {totals['current']}"
        f" | blocked: {totals['blocked']} | without history: {len(plan.unmapped)}"
    )


def main(argv: list[str] | None = None) -> int:
    options = _arguments(argv)
    try:
        client = make_client()
        plan = planner.build_plan(
            planner.list_all_pages(client), options.projects_root, fetch=not options.no_fetch, only=options.project
        )
    except (RuntimeError, WikiJsError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    unknown = set(options.project or []) - {project.repo for project in plan.projects}
    if unknown:
        print(f"Error: no wiki pages for project(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    if options.command == "plan":
        _print_plan(plan)
        return 0

    work = [project for project in plan.projects if project.to_check]
    report_dir = REPORT_ROOT / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    ask = partial(claude_run.ask, settings=claude_run.Settings(model=options.model, effort=options.effort))
    print(f"{len(work)} project(s) to check, reports in {report_dir}")
    for number, project in enumerate(work, start=1):
        print(f"[{number}/{len(work)}] {project.repo}: {len(project.to_check)} page(s)", flush=True)
        result = checker.check_project(project, client, ask, report_dir)
        confirmed = sum(f.get("status") == "confirmed" for f in result.findings)
        print(
            f"    verified: {len(result.marked)} | findings: {len(result.findings)} ({confirmed} confirmed)"
            f" | report: {result.report}",
            flush=True,
        )
        if result.error:
            print(
                f"Stopped at {project.repo}: {result.error}\n"
                "Verified pages are recorded; start again to continue with the rest.",
                file=sys.stderr,
            )
            return 1
    return 0
