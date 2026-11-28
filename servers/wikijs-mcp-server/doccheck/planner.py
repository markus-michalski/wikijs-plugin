"""Which wiki pages need a source check. Reads the wiki, the history DB and git only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools import history, pages
from tools.validation import MAX_PAGE_LIMIT

from doccheck import projects

Key = tuple[str, str]  # (page path, locale)


@dataclass
class PagePlan:
    path: str
    locale: str
    state: str  # current | check | blocked
    reason: str = ""


@dataclass
class ProjectPlan:
    repo: str
    checkout: Path | None
    target: projects.Target | None
    pages: list[PagePlan] = field(default_factory=list)
    note: str = ""

    @property
    def to_check(self) -> list[PagePlan]:
        return [page for page in self.pages if page.state == "check"]


@dataclass
class Plan:
    projects: list[ProjectPlan]
    unmapped: list[Key]


def list_all_pages(client: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    while True:
        result = pages.list_pages(client, limit=MAX_PAGE_LIMIT, offset=len(found))
        found.extend(result["pages"])
        pagination = result["pagination"]
        if not result["pages"] and len(found) < pagination["total_count"]:
            raise RuntimeError(f"page listing incomplete: {len(found)} of {pagination['total_count']}")
        if not pagination["has_more"]:
            return found


def _state(checkout: Path, target: projects.Target, page: dict[str, Any], verified: dict[str, Any] | None) -> PagePlan:
    path, locale = page["path"], page["locale"]
    if verified is None:
        return PagePlan(path, locale, "check", "never verified")
    if verified["page_updated_at"] != page.get("updatedAt"):
        return PagePlan(path, locale, "check", "page changed since verification")
    sha = projects.resolve_commit(checkout, verified["source_ref"])
    if sha is None:
        return PagePlan(path, locale, "check", "verified commit unknown in checkout")
    if projects.git(checkout, "diff", "--quiet", sha, target.sha).returncode != 0:
        return PagePlan(path, locale, "check", "code changed since verification")
    return PagePlan(path, locale, "current")


def build_plan(
    listing: Sequence[dict[str, Any]], root: Path, fetch: bool = True, only: Sequence[str] | None = None
) -> Plan:
    verified = {(r["page_path"], r["locale"]): r for r in history.get_verified_refs()}
    written = history.latest_sources()

    def source_of(key: Key) -> str:
        row = verified.get(key) or written.get(key)
        return row["source_repo"] if row else ""

    repo_by_path: dict[str, str] = {}
    for key in sorted(set(verified) | set(written)):
        repo_by_path.setdefault(key[0], source_of(key))

    grouped: dict[str, list[dict[str, Any]]] = {}
    unmapped: list[Key] = []
    for page in listing:
        key = (page["path"], page["locale"])
        repo = source_of(key) or repo_by_path.get(page["path"], "")
        if repo:
            grouped.setdefault(repo, []).append(page)
        else:
            unmapped.append(key)

    checkouts = projects.discover(root)
    plans: list[ProjectPlan] = []
    for repo in sorted(grouped):
        if only is not None and repo not in only:
            continue
        members = sorted(grouped[repo], key=lambda p: (p["path"], p["locale"]))
        checkout = checkouts.get(repo.split("/")[-1])
        if checkout is None:
            blocked = [PagePlan(p["path"], p["locale"], "blocked", "no checkout") for p in members]
            plans.append(ProjectPlan(repo, None, None, blocked))
            continue
        note = projects.fetch(checkout) if fetch else ""
        refs = [
            row["source_ref"]
            for p in members
            for row in (verified.get((p["path"], p["locale"])), written.get((p["path"], p["locale"])))
            if row
        ]
        try:
            target = projects.select_target(checkout, refs)
        except projects.ProjectError as error:
            blocked = [PagePlan(p["path"], p["locale"], "blocked", str(error)) for p in members]
            plans.append(ProjectPlan(repo, checkout, None, blocked))
            continue
        states = [_state(checkout, target, p, verified.get((p["path"], p["locale"]))) for p in members]
        plans.append(ProjectPlan(repo, checkout, target, states, note))
    return Plan(plans, unmapped)
