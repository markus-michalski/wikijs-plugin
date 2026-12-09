"""Which wiki pages need a source check. Reads the wiki, the history DB and git only."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools import history, pages
from tools.client import WikiJsError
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
    """Every page once. The listing is paged search, so entries can repeat while others are missed."""
    found: dict[Key, dict[str, Any]] = {}
    offset = 0
    while True:
        # The plan never reads isPublished; skipping it spares a full draft search per chunk.
        result = pages.list_pages(client, limit=MAX_PAGE_LIMIT, offset=offset, publish_state=False)
        for page in result["pages"]:
            found[(page["path"], page["locale"])] = page
        offset += len(result["pages"])
        pagination = result["pagination"]
        if not pagination["has_more"] or not result["pages"]:
            break
    if len(found) < pagination["total_count"]:
        raise RuntimeError(f"page listing incomplete: {len(found)} of {pagination['total_count']}")
    return list(found.values())


def _state(
    client: Any, checkout: Path, target: projects.Target, key: Key, verified: dict[str, Any] | None, flagged: bool
) -> PagePlan:
    path, locale = key
    if flagged:
        return PagePlan(path, locale, "check", "finding after verification")
    if verified is None:
        return PagePlan(path, locale, "check", "never verified")
    try:
        # The listing comes from the search index, which can lag behind an edit.
        updated_at = pages.get_page(client, path=path, locale=locale).get("updatedAt")
    except (ValueError, WikiJsError) as error:
        # A transient API error on one page blocks only that page, not the whole plan.
        # One that hits every page (a rejected login, an unreachable wiki) stops the plan.
        if isinstance(error, WikiJsError) and error.systemic:
            raise
        return PagePlan(path, locale, "blocked", f"not readable: {error}")
    if verified["page_updated_at"] != updated_at:
        return PagePlan(path, locale, "check", "page changed since verification")
    sha = projects.resolve_commit(checkout, verified["source_ref"])
    if sha is None:
        return PagePlan(path, locale, "check", "verified commit unknown in checkout")
    if projects.git(checkout, "diff", "--quiet", sha, target.sha).returncode != 0:
        return PagePlan(path, locale, "check", "code changed since verification")
    return PagePlan(path, locale, "current")


def build_plan(
    listing: Sequence[dict[str, Any]],
    root: Path,
    *,
    client: Any,
    fetch: bool = True,
    only: Sequence[str] | None = None,
) -> Plan:
    verified = {(r["page_path"], r["locale"]): r for r in history.get_verified_refs()}
    written = history.latest_sources()
    named = history.current_sources()
    flagged = history.flagged_pages()

    def repos_of(key: Key) -> set[str]:
        """The page's own repositories, else those of its other locales."""
        return named.get(key) or set().union(*(repos for other, repos in named.items() if other[0] == key[0]))

    def assigned(key: Key) -> str:
        if key in written:
            return str(written[key]["source_repo"])
        siblings = sorted(other for other in written if other[0] == key[0])
        return str(written[siblings[0]]["source_repo"]) if siblings else ""

    grouped: dict[str, list[Key]] = {}
    unmapped: list[Key] = []
    for page in listing:
        key = (page["path"], page["locale"])
        if repo := assigned(key):
            grouped.setdefault(repo, []).append(key)
        else:
            unmapped.append(key)

    checkouts = projects.discover(root)

    def several_sources(key: Key) -> str:
        """A page fed by several checkouts cannot be judged against one of them."""
        repos = repos_of(key)
        distinct = {checkouts[name] for repo in repos if (name := repo.split("/")[-1]) in checkouts}
        return f"several source repositories: {', '.join(sorted(repos))}" if len(distinct) > 1 else ""

    plans: list[ProjectPlan] = []
    for repo in sorted(grouped):
        if only is not None and repo not in only:
            continue
        members = sorted(grouped[repo])
        checkout = checkouts.get(repo.split("/")[-1])
        if checkout is None:
            blocked = [PagePlan(*key, "blocked", "no checkout") for key in members]
            plans.append(ProjectPlan(repo, None, None, blocked))
            continue
        note = projects.fetch(checkout) if fetch else ""
        mixed = {key: reason for key in members if (reason := several_sources(key))}
        refs = [
            row["source_ref"]
            for key in members
            if key not in mixed
            for row in (verified.get(key), written.get(key))
            if row
        ]
        try:
            target = projects.select_target(checkout, refs)
        except projects.ProjectError as error:
            blocked = [PagePlan(*key, "blocked", str(error)) for key in members]
            plans.append(ProjectPlan(repo, checkout, None, blocked, note))
            continue
        states = [
            PagePlan(*key, "blocked", mixed[key])
            if key in mixed
            else _state(client, checkout, target, key, verified.get(key), key in flagged)
            for key in members
        ]
        plans.append(ProjectPlan(repo, checkout, target, states, note))
    return Plan(plans, unmapped)
