"""Which pages need a check, against which commit."""

from __future__ import annotations

import pytest
from doccheck import planner, projects
from tools import history

from tests.doccheck_helpers import FakeWiki, commit, git, make_repo

STAMP = "2026-01-01T00:00:00Z"


@pytest.fixture
def root(tmp_path):
    return tmp_path / "projekte"


def verified(path: str, ref: str, repo: str = "plugin", locale: str = "de", stamp: str = STAMP) -> None:
    history.mark_verified(page_path=path, locale=locale, source_repo=repo, source_ref=ref, page_updated_at=stamp)


def plan_for(wiki: FakeWiki, root, **options):
    return planner.build_plan(planner.list_all_pages(wiki), root, fetch=False, **options)


def only_page(plan):
    (project,) = plan.projects
    (page,) = project.pages
    return page


def test_discover_finds_checkouts_by_directory_and_remote_name(root):
    repo = make_repo(root, "short-name")
    git(repo, "remote", "add", "origin", "git@github.com:me/long-name.git")
    (root / "not-a-repo").mkdir()

    found = projects.discover(root)

    assert found == {"short-name": repo, "long-name": repo}


def test_a_remote_name_claimed_twice_is_not_guessed(root):
    for name in ("one", "two"):
        git(make_repo(root, name), "remote", "add", "origin", "git@github.com:me/shared.git")

    assert "shared" not in projects.discover(root)


def test_a_directory_name_wins_over_a_remote_alias(root):
    real = make_repo(root, "plugin")
    git(make_repo(root, "fork"), "remote", "add", "origin", "git@github.com:me/plugin.git")

    assert projects.discover(root)["plugin"] == real


def test_target_is_the_latest_release_tag(root):
    repo = make_repo(root, "plugin")
    for tag in ("v1.9.0", "v1.10.0", "v2.0.0-rc1"):
        git(repo, "tag", tag)
    released = git(repo, "rev-parse", "HEAD")
    commit(repo, "src/app.txt", "unreleased")

    target = projects.select_target(repo, [released])

    assert (target.name, target.sha) == ("v1.10.0", released)
    assert target.note == ""


def test_pages_newer_than_the_release_are_checked_against_the_branch(root):
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")
    newer = commit(repo, "src/app.txt", "two")

    target = projects.select_target(repo, [newer])

    assert target.sha == newer
    assert "newer than" in target.note


def test_without_tags_the_current_commit_is_the_target(root):
    repo = make_repo(root, "plugin")

    assert projects.select_target(repo, []).sha == git(repo, "rev-parse", "HEAD")


def test_unknown_refs_do_not_disturb_the_target(root):
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")

    assert projects.select_target(repo, ["0" * 40]).name == "v1.0.0"


def test_verified_and_unchanged_is_current(root):
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))

    page = only_page(plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root))

    assert page.state == "current"


@pytest.mark.parametrize(
    "arrange, reason",
    [
        (lambda repo, wiki: commit(repo, "tests/only_a_test.txt", "t"), "code changed"),
        (lambda repo, wiki: wiki.touch("plugin/hub", "de", "2026-02-02T00:00:00Z"), "page changed"),
    ],
    ids=["any-code-change", "page-edited"],
)
def test_changes_require_a_check(root, arrange, reason):
    """Nothing is skipped by guessing relevance: any difference counts."""
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    arrange(repo, wiki)

    page = only_page(plan_for(wiki, root))

    assert page.state == "check"
    assert reason in page.reason


def test_an_unknown_verified_commit_requires_a_check(root):
    make_repo(root, "plugin")
    verified("plugin/hub", "0" * 40)

    page = only_page(plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root))

    assert (page.state, "unknown" in page.reason) == ("check", True)


def test_a_written_but_never_verified_page_requires_a_check(root):
    make_repo(root, "plugin")
    history.log_page_change(page_path="plugin/hub", locale="de", source_repo="plugin", source_ref="abc")

    page = only_page(plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root))

    assert (page.state, page.reason) == ("check", "never verified")


def test_a_locale_without_history_belongs_to_its_siblings_project(root):
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))

    plan = plan_for(FakeWiki({("plugin/hub", "de"): "x", ("plugin/hub", "en"): "y"}), root)

    (project,) = plan.projects
    assert [(p.locale, p.state) for p in project.pages] == [("de", "current"), ("en", "check")]
    assert plan.unmapped == []


def test_pages_without_any_history_are_listed_as_unmapped(root):
    make_repo(root, "plugin")

    plan = plan_for(FakeWiki({("home", "de"): "x"}), root)

    assert plan.projects == []
    assert plan.unmapped == [("home", "de")]


def test_a_missing_checkout_blocks_the_project(root):
    root.mkdir()
    verified("gone/hub", "abc", repo="gone")

    plan = plan_for(FakeWiki({("gone/hub", "de"): "x"}), root)

    (project,) = plan.projects
    assert project.checkout is None
    assert only_page(plan).state == "blocked"
    assert project.to_check == []


def test_only_limits_the_plan_to_the_named_projects(root):
    for name in ("a", "b"):
        repo = make_repo(root, name)
        verified(f"{name}/hub", git(repo, "rev-parse", "HEAD"), repo=name)

    plan = plan_for(FakeWiki({("a/hub", "de"): "x", ("b/hub", "de"): "y"}), root, only=["b"])

    assert [p.repo for p in plan.projects] == ["b"]


def test_the_listing_is_read_completely():
    wiki = FakeWiki({(f"p/{n:03}", "de"): "x" for n in range(450)})

    assert len(planner.list_all_pages(wiki)) == 450


def test_an_incomplete_listing_is_an_error():
    class Short(FakeWiki):
        def list_pages(self, locale=None, limit=100, offset=0):
            return {"pages": [], "total": 3}

    with pytest.raises(RuntimeError, match="incomplete"):
        planner.list_all_pages(Short())
