"""Which pages need a check, against which commit."""

from __future__ import annotations

import os

import httpx
import pytest
from doccheck import planner, projects
from tools import history
from tools.client import WikiJsError

from tests.doccheck_helpers import STAMP, FakeWiki, commit, failing_client, git, make_repo


@pytest.fixture
def root(tmp_path):
    return tmp_path / "projekte"


def verified(path: str, ref: str, repo: str = "plugin", locale: str = "de", stamp: str = STAMP) -> None:
    history.mark_verified(page_path=path, locale=locale, source_repo=repo, source_ref=ref, page_updated_at=stamp)


def plan_for(wiki: FakeWiki, root, **options):
    return planner.build_plan(planner.list_all_pages(wiki), root, client=wiki, fetch=False, **options)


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


def test_a_page_fed_by_several_checkouts_is_not_judged_against_one(root):
    for name in ("one", "two"):
        make_repo(root, name)
        history.log_page_change(page_path="overview", locale="de", source_repo=name, source_ref="x")

    plan = plan_for(FakeWiki({("overview", "de"): "x", ("overview", "en"): "y"}), root)

    (project,) = plan.projects
    assert {p.state for p in project.pages} == {"blocked"}
    assert "several source repositories: one, two" in project.pages[0].reason


def test_the_newest_entry_decides_the_repository(root):
    """A renamed project: only the new name has a checkout."""
    repo = make_repo(root, "new-name")
    verified("plugin/hub", "abc", repo="old-name")
    history.log_page_change(
        page_path="plugin/hub", locale="de", source_repo="new-name", source_ref=git(repo, "rev-parse", "HEAD")
    )

    (project,) = plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root).projects

    assert (project.repo, project.pages[0].state) == ("new-name", "check")


def test_current_is_decided_by_the_page_itself_not_the_search_index(root):
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    listing = planner.list_all_pages(wiki)
    wiki.touch("plugin/hub", "de", "2026-02-02T00:00:00Z")

    (project,) = planner.build_plan(listing, root, client=wiki, fetch=False).projects

    assert (project.pages[0].state, project.pages[0].reason) == ("check", "page changed since verification")


def test_a_verified_page_that_cannot_be_read_is_blocked(root):
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    listing = planner.list_all_pages(wiki)
    wiki.pages.clear()

    (project,) = planner.build_plan(listing, root, client=wiki, fetch=False).projects

    assert project.pages[0].state == "blocked"
    assert "not readable" in project.pages[0].reason


def test_a_transient_api_error_on_one_page_blocks_only_that_page(root):
    """A WikiJsError (timeout, 5xx) from one page read must block that page, not abort the
    whole plan — a single flaky page would otherwise stop every project's planning (#44)."""
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    listing = planner.list_all_pages(wiki)

    def boom(path, locale="en", *, full=False):
        raise WikiJsError("Request timed out. Please try again.")

    wiki.get_page_by_path = boom  # type: ignore[method-assign]

    (project,) = planner.build_plan(listing, root, client=wiki, fetch=False).projects

    assert project.pages[0].state == "blocked"
    assert "not readable" in project.pages[0].reason


@pytest.mark.parametrize(
    "make_client",
    [
        lambda: failing_client(status=401),
        lambda: failing_client(status=503),
        lambda: failing_client(status=502),
        lambda: failing_client(status=429),
        lambda: failing_client(error=httpx.ConnectError("refused")),
        lambda: failing_client(error=httpx.ConnectTimeout("no route")),
    ],
    ids=["login-401", "proxy-503", "proxy-502", "limit-429", "refused", "dropped-packets"],
)
def test_a_failure_that_hits_every_page_stops_the_plan(root, make_client):
    """An expired token or an unreachable wiki is not a problem of one page. Marking every
    page 'not readable' would end a run that looks fine and has done nothing. The errors come
    from a real client, so this is what a run sees."""
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    listing = planner.list_all_pages(wiki)
    wiki.get_page_by_path = make_client().get_page_by_path  # type: ignore[method-assign]

    with pytest.raises(WikiJsError):
        planner.build_plan(listing, root, client=wiki, fetch=False)


@pytest.mark.parametrize(
    "make_client",
    [
        lambda: failing_client(status=403),
        lambda: failing_client(status=504),
        lambda: failing_client(error=httpx.ReadTimeout("slow")),
    ],
    ids=["forbidden-403", "gateway-timeout-504", "read-timeout"],
)
def test_a_failure_of_one_page_only_blocks_that_page(root, make_client):
    """A page the token may not read (Wiki.js grants access per path), or one so large that the
    gateway or the read times out, must not stop the plan."""
    repo = make_repo(root, "plugin")
    verified("plugin/hub", git(repo, "rev-parse", "HEAD"))
    wiki = FakeWiki({("plugin/hub", "de"): "x"})
    listing = planner.list_all_pages(wiki)
    wiki.get_page_by_path = make_client().get_page_by_path  # type: ignore[method-assign]

    (project,) = planner.build_plan(listing, root, client=wiki, fetch=False).projects

    assert project.pages[0].state == "blocked"
    assert "not readable" in project.pages[0].reason


def test_a_repeated_listing_entry_does_not_hide_a_missing_page():
    class Shifting(FakeWiki):
        def list_pages(self, locale=None, limit=100, offset=0, publish_state=True):
            return {"pages": [self._page(("a", "de"))] * 2, "total": 2}

    with pytest.raises(RuntimeError, match="incomplete: 1 of 2"):
        planner.list_all_pages(Shifting({("a", "de"): "x", ("b", "de"): "y"}))


def test_release_tags_are_compared_as_versions(root):
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")
    newest = commit(repo, "src/app.txt", "two")
    git(repo, "tag", "2.0.0")

    assert projects.select_target(repo, []).sha == newest


def side_commit(repo) -> str:
    """A commit that neither the release nor main contains, as after a squash merge."""
    git(repo, "checkout", "-q", "-b", "side")
    sha = commit(repo, "src/side.txt", "s")
    git(repo, "checkout", "-q", "main")
    return sha


def test_commits_outside_release_and_branch_forbid_marking(root):
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")

    target = projects.select_target(repo, [side_commit(repo)])

    assert (target.name, target.markable) == ("HEAD", False)
    assert "not recorded as verified" in target.note


def test_a_feature_branch_checkout_is_never_a_markable_target(root):
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")
    git(repo, "checkout", "-q", "-b", "feature")
    newer = commit(repo, "src/app.txt", "unfinished")

    target = projects.select_target(repo, [newer])

    assert (target.sha, target.markable) == (newer, False)


def test_a_stale_detached_checkout_is_never_a_markable_target(root):
    repo = make_repo(root, "plugin")
    old = git(repo, "rev-parse", "HEAD")
    commit(repo, "src/app.txt", "two")
    git(repo, "tag", "v1.0.0")
    side = side_commit(repo)
    git(repo, "checkout", "-q", "--detach", old)

    target = projects.select_target(repo, [side])

    assert target.markable is False


def clone_of(root, tmp_path):
    origin = make_repo(tmp_path / "origin", "plugin")
    root.mkdir()
    git(root, "clone", "-q", str(origin), "plugin")
    return origin, root / "plugin"


def test_the_remote_default_branch_holds_newer_pages(root, tmp_path):
    origin, repo = clone_of(root, tmp_path)
    git(repo, "tag", "v1.0.0")
    newer = commit(origin, "src/app.txt", "two")
    assert projects.fetch(repo) == ""

    target = projects.select_target(repo, [newer])

    assert (target.name, target.sha, target.markable) == ("origin/main", newer, True)


def test_fetch_brings_new_releases(root, tmp_path):
    origin, repo = clone_of(root, tmp_path)
    released = commit(origin, "src/app.txt", "two")
    git(origin, "tag", "v2.0.0")

    assert projects.fetch(repo) == ""
    assert projects.resolve_commit(repo, "v2.0.0") == released


def test_a_failed_fetch_leaves_a_note(root):
    repo = make_repo(root, "plugin")
    git(repo, "remote", "add", "origin", str(root / "does-not-exist"))

    assert "fetch failed" in projects.fetch(repo)


def without_configured_ssh(monkeypatch):
    """Independent of how the machine running the tests is set up."""
    for name in ("GIT_SSH", "GIT_SSH_VARIANT", "GIT_SSH_COMMAND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def test_git_never_waits_for_input_and_reads_utf8(root, tmp_path, monkeypatch):
    origin, repo = clone_of(root, tmp_path)
    seen = []
    real = projects.subprocess.run

    def run(command, **options):
        seen.append((command, options))
        return real(command, **options)

    monkeypatch.setattr(projects.subprocess, "run", run)
    without_configured_ssh(monkeypatch)
    projects.fetch(repo)
    projects.clone_at(repo, projects.resolve_commit(repo, "HEAD"), tmp_path / "clone")

    for command, options in seen:
        assert options["stdin"] == projects.subprocess.DEVNULL, command
        assert options["env"]["GIT_TERMINAL_PROMPT"] == "0", command
        assert (options["encoding"], options["errors"]) == ("utf-8", "replace"), command
    (fetching,) = [options for command, options in seen if "fetch" in command]
    assert fetching["env"]["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"


def test_verifying_with_the_right_repository_clears_a_wrong_entry(root):
    """One mistaken entry must not block a page for good."""
    for name in ("right", "wrong"):
        make_repo(root, name)
    sha = git(root / "right", "rev-parse", "HEAD")
    history.log_page_change(page_path="plugin/hub", locale="de", source_repo="wrong", source_ref="x")
    history.log_page_change(page_path="plugin/hub", locale="de", source_repo="right", source_ref=sha)
    assert plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root).projects[0].pages[0].state == "blocked"

    verified("plugin/hub", sha, repo="right")

    (project,) = plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root).projects
    assert (project.repo, project.pages[0].state) == ("right", "current")


def test_refs_of_a_page_with_several_sources_do_not_decide_the_target(root):
    for name in ("one", "two"):
        make_repo(root, name)
    git(root / "two", "tag", "v1.0.0")
    outside = side_commit(root / "two")
    history.log_page_change(page_path="overview", locale="de", source_repo="one", source_ref="x")
    history.log_page_change(page_path="overview", locale="de", source_repo="two", source_ref=outside)
    history.log_page_change(page_path="two/hub", locale="de", source_repo="two", source_ref="x")

    (project,) = plan_for(FakeWiki({("overview", "de"): "x", ("two/hub", "de"): "y"}), root).projects

    assert (project.repo, project.target.name, project.target.markable) == ("two", "v1.0.0", True)


def test_without_origin_head_the_remote_main_branch_is_used(root, tmp_path):
    origin, repo = clone_of(root, tmp_path)
    git(repo, "remote", "set-head", "origin", "--delete")
    git(repo, "tag", "v1.0.0")
    newer = commit(origin, "src/app.txt", "two")
    projects.fetch(repo)

    target = projects.select_target(repo, [newer])

    assert (target.name, target.markable) == ("origin/main", True)


def test_master_counts_as_a_default_branch(root):
    repo = make_repo(root, "plugin")
    git(repo, "branch", "-m", "master")

    assert projects.select_target(repo, []).markable is True


@pytest.mark.parametrize(
    "environment, setting",
    [({"GIT_SSH": "plink"}, None), ({"GIT_SSH_VARIANT": "plink"}, None),
     ({"GIT_SSH_COMMAND": "ssh -i key"}, None), ({}, "plink.exe")],
    ids=["git-ssh", "variant", "command", "core-ssh-command"],
)
def test_a_configured_ssh_is_left_alone(root, tmp_path, monkeypatch, environment, setting):
    _, repo = clone_of(root, tmp_path)
    if setting:
        git(repo, "config", "core.sshCommand", setting)
    without_configured_ssh(monkeypatch)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    seen = []
    real = projects.subprocess.run

    def run(command, **options):
        seen.append((command, options))
        return real(command, **options)

    monkeypatch.setattr(projects.subprocess, "run", run)
    projects.fetch(repo)

    (fetching,) = [options for command, options in seen if "fetch" in command]
    assert fetching["env"].get("GIT_SSH_COMMAND") == environment.get("GIT_SSH_COMMAND")


def test_a_locale_inherits_only_from_its_own_path(root):
    for name in ("one", "two"):
        make_repo(root, name)
    history.log_page_change(page_path="one/hub", locale="de", source_repo="one", source_ref="x")
    history.log_page_change(page_path="two/hub", locale="de", source_repo="two", source_ref="x")

    plan = plan_for(FakeWiki({("one/hub", "de"): "x", ("one/hub", "en"): "y", ("two/hub", "de"): "z"}), root)

    assert {p.repo: [page.state for page in p.pages] for p in plan.projects} == {
        "one": ["check", "check"],
        "two": ["check"],
    }


def test_each_locale_keeps_its_own_repository(root):
    for name in ("one", "two"):
        make_repo(root, name)
    history.log_page_change(page_path="p/hub", locale="de", source_repo="one", source_ref="x")
    history.log_page_change(page_path="p/hub", locale="en", source_repo="two", source_ref="x")

    plan = plan_for(FakeWiki({("p/hub", "de"): "x", ("p/hub", "en"): "y"}), root)

    assert [(p.repo, p.pages[0].state) for p in plan.projects] == [("one", "check"), ("two", "check")]


def test_a_checkout_without_commits_blocks_its_project(root):
    empty = root / "plugin"
    empty.mkdir(parents=True)
    git(empty, "init", "-q")
    history.log_page_change(page_path="plugin/hub", locale="de", source_repo="plugin", source_ref="x")

    (project,) = plan_for(FakeWiki({("plugin/hub", "de"): "x"}), root).projects

    assert project.target is None
    assert (project.pages[0].state, "no commit" in project.pages[0].reason) == ("blocked", True)


def test_without_a_release_there_is_no_note_about_one(root):
    repo = make_repo(root, "plugin")

    assert projects.select_target(repo, []).note == ""


@pytest.mark.parametrize("ref", ["", "-x", "--all"])
def test_a_ref_that_is_empty_or_looks_like_an_option_is_unknown(root, ref):
    assert projects.resolve_commit(make_repo(root, "plugin"), ref) is None


def test_the_listing_is_read_completely():
    wiki = FakeWiki({(f"p/{n:03}", "de"): "x" for n in range(450)})

    assert len(planner.list_all_pages(wiki)) == 450


def test_the_listing_does_not_scan_for_drafts():
    """The plan never reads isPublished, so every chunk of the listing would pay for a full
    draft search for nothing."""
    asked = []

    class Recording(FakeWiki):
        def list_pages(self, locale=None, limit=100, offset=0, publish_state=True):
            asked.append(publish_state)
            return super().list_pages(locale, limit, offset)

    wiki = Recording({(f"p/{n:03}", "de"): "x" for n in range(250)})

    assert len(planner.list_all_pages(wiki)) == 250
    assert len(asked) > 1, "the listing should need several chunks for this test to mean anything"
    assert set(asked) == {False}


def test_an_incomplete_listing_is_an_error():
    class Short(FakeWiki):
        def list_pages(self, locale=None, limit=100, offset=0, publish_state=True):
            return {"pages": [], "total": 3}

    with pytest.raises(RuntimeError, match="incomplete"):
        planner.list_all_pages(Short())
