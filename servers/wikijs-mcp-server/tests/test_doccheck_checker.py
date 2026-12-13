"""What keeps a verification trustworthy: nothing unread, nothing forgotten, nothing paid twice."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from pathlib import Path

import httpx
import pytest
from doccheck import checker, claude_run, planner, projects, state
from tools import history
from tools.client import WikiJsClient, WikiJsError
from tools.validation import CHARACTER_LIMIT

from tests.doccheck_helpers import STAMP, FakeWiki, commit, failing_client, git, make_repo


class Reviewer:
    """Passes every page of a batch; reports the findings configured for that batch."""

    def __init__(self, findings=None, fail_on=None, undocumented=(), judge="confirmed", silent=()):
        self.findings = findings or {}
        self.fail_on = fail_on or {}
        self.undocumented = list(undocumented)
        self.judge = judge
        self.silent = set(silent)  # pages no run gives a verdict for
        self.calls: list[str] = []

    def __call__(self, prompt: str, schema: dict, cwd: Path) -> dict:
        batch = schema["properties"]["pages"] if "pages" in schema["properties"] else None
        label = batch["items"]["properties"]["page"]["enum"][0] if batch else "adjudication"
        self.calls.append(label)
        if len(self.calls) in self.fail_on:
            raise self.fail_on[len(self.calls)]
        if batch is None:
            ids = re.findall(r'"id": "(F\d+)"', prompt)
            return {"findings": [{"id": i, "verdict": self.judge, "evidence": "line 1"} for i in ids]}
        files = batch["items"]["properties"]["page"]["enum"]
        return {
            "pages": [{"page": f, "verdict": "pass", "claims_checked": 2} for f in files if f not in self.silent],
            "findings": [finding(target) for target in self.findings.get(label, [])],
            "undocumented": list(self.undocumented),
        }


def finding(page: str) -> dict:
    return {"page": page, "section": "S", "claim": "C", "actual": "A", "source": "src/app.txt", "severity": "fail"}


def file_of(name: str) -> str:
    return f"pages/en/plugin/{name}.md"


class World:
    """A released repository and wiki pages that were written, optionally verified, at its release.

    The pages in `names` are due for a check: their earlier verification was withdrawn. The
    ones in `new` were never verified.
    """

    def __init__(self, tmp_path: Path, names=("a", "b"), current=(), new=()):
        self.root = tmp_path / "projekte"
        self.reports = tmp_path / "reports"
        self.repo = make_repo(self.root, "plugin")
        git(self.repo, "tag", "v1.0.0")
        self.sha = git(self.repo, "rev-parse", "HEAD")
        self.wiki = FakeWiki({(f"plugin/{n}", "en"): n for n in (*names, *current, *new)})
        for name in (*names, *new):
            history.log_page_change(page_path=f"plugin/{name}", locale="en", source_repo="plugin", source_ref=self.sha)
        for name in names:
            page = {"page_path": f"plugin/{name}", "locale": "en", "source_repo": "plugin", "source_ref": self.sha}
            history.mark_verified(**page, page_updated_at=STAMP)
            history.flag_finding(**page, page_updated_at=STAMP)
        for name in current:
            history.mark_verified(
                page_path=f"plugin/{name}", locale="en", source_repo="plugin", source_ref=self.sha,
                page_updated_at=STAMP,
            )

    def plan(self):
        listing = planner.list_all_pages(self.wiki)
        (project,) = planner.build_plan(listing, self.root, fetch=False, client=self.wiki).projects
        return project

    def check(self, ask, run="r1", client=None, **options):
        return checker.check_project(self.plan(), client or self.wiki, ask, self.reports / run, **options)


def verified() -> list[str]:
    return [row["page_path"].removeprefix("plugin/") for row in history.get_verified_refs()]


def report(result) -> str:
    return result.report.read_text(encoding="utf-8")


@pytest.fixture
def one_per_batch(monkeypatch):
    monkeypatch.setattr(checker, "PATHS_PER_RUN", 1)


# --- the first verification of a page needs a person ------------------------------------


def test_the_unattended_run_marks_without_a_client(tmp_path, monkeypatch):
    """#61: mark_verified checks the locale only when it gets a client. doc-check marks
    pages it has just read; a client here would add a request per run and could abort
    the run on a page whose locale was switched off since."""
    world = World(tmp_path, names=("a",), new=("n",))
    calls = []
    real = checker.pages.mark_verified

    def spy(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(checker.pages, "mark_verified", spy)

    world.check(Reviewer())

    assert calls
    assert all(kwargs.get("client") is None for kwargs in calls)


def test_a_page_that_was_never_verified_waits_for_confirmation(tmp_path):
    world = World(tmp_path, names=("a",), new=("n",))

    result = world.check(Reviewer())

    assert verified() == ["a"]
    assert result.marked == [("plugin/a", "en")]
    assert result.unconfirmed == {("plugin/n", "en"): STAMP}
    (line,) = [line for line in report(result).splitlines() if "`plugin/n`" in line]
    assert "wartet auf Bestätigung" in line
    assert f"sourceRepo `plugin`, sourceRef `{world.sha}`, pageUpdatedAt `{STAMP}`" in line


def test_waiting_for_confirmation_costs_no_further_calls(tmp_path):
    world = World(tmp_path, names=(), new=("n",))
    reviewer = Reviewer()
    world.check(reviewer)
    calls = len(reviewer.calls)

    result = world.check(reviewer, run="r2")

    assert len(reviewer.calls) == calls
    assert list(result.unconfirmed) == [("plugin/n", "en")]
    assert verified() == []


def test_a_confirmed_page_is_current(tmp_path):
    world = World(tmp_path, names=(), new=("n",))
    result = world.check(Reviewer())

    history.mark_verified(
        page_path="plugin/n", locale="en", source_repo="plugin", source_ref=world.sha,
        page_updated_at=result.unconfirmed[("plugin/n", "en")],
    )

    assert [page.state for page in world.plan().pages] == ["current"]


# --- everything that is marked was read ------------------------------------------------


def test_long_pages_reach_the_runs_complete(tmp_path):
    world = World(tmp_path, names=("a",))
    text = "x" * (CHARACTER_LIMIT + 500) + "TAIL"

    def handler(request: httpx.Request) -> httpx.Response:
        page = {"id": "a" * 32, "path": "plugin/a", "locale": "en", "title": "a", "content": text, "updatedAt": STAMP}
        return httpx.Response(200, json=page)

    client = WikiJsClient("https://wiki.example.org", "t", site_id="s", transport=httpx.MockTransport(handler))
    seen = []

    def ask(prompt, schema, cwd):
        seen.append((cwd / file_of("a")).read_text(encoding="utf-8"))
        return Reviewer()(prompt, schema, cwd)

    world.check(ask, client=client)

    assert seen and seen[0] == text


# --- findings count wherever they come from --------------------------------------------


@pytest.mark.parametrize("raised_by, about", [("a", "b"), ("b", "a")], ids=["later-page", "earlier-page"])
def test_a_finding_from_another_batch_blocks_verification(tmp_path, one_per_batch, raised_by, about):
    world = World(tmp_path)
    reviewer = Reviewer(findings={file_of(raised_by): [file_of(about)]})

    result = world.check(reviewer)

    assert about not in verified()
    assert f"`plugin/{about}` (en): offen" in report(result)


def test_a_finding_on_a_verified_page_makes_it_due_again(tmp_path):
    world = World(tmp_path, names=("a",), current=("c",))

    result = world.check(Reviewer(findings={file_of("a"): [file_of("c")]}))

    assert "c" not in verified(), "docs-wiki must not use the old marker as a clean baseline"
    (page,) = [p for p in world.plan().pages if p.path == "plugin/c"]
    assert (page.state, page.reason) == ("check", "finding after verification")
    assert "verifiziert, aber neue Fundstelle: Verifizierung zurückgezogen" in report(result)


def test_a_refuted_finding_leaves_a_verified_page_alone(tmp_path):
    world = World(tmp_path, names=("a",), current=("c",))

    world.check(Reviewer(findings={file_of("a"): [file_of("c")]}, judge="refuted"))

    assert "c" in verified()


def test_finding_ids_are_unique_and_undocumented_items_listed_once(tmp_path, one_per_batch):
    world = World(tmp_path)
    item = {"item": "app:command", "category": "CLI", "source": "src/app.txt", "suggested_page": "plugin/a"}
    reviewer = Reviewer(findings={file_of(n): [file_of(n)] for n in "ab"}, undocumented=[item])

    result = world.check(reviewer)

    assert [f["id"] for f in result.findings] == ["F1", "F2", "F3", "F4"]
    assert report(result).count("app:command") == 1


# --- a new run continues ---------------------------------------------------------------


def test_pages_found_open_are_not_checked_again(tmp_path):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(findings={file_of("a"): [file_of("a")]}))
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == []
    assert "aus früherem Lauf" in report(result)
    assert "### F1 " in report(result), "the earlier findings stay in the report"


def test_a_stopped_project_continues_with_the_unchecked_batches(tmp_path, one_per_batch):
    world = World(tmp_path)
    world.check(Reviewer(fail_on={3: claude_run.ClaudeFailed("limit")}))
    assert verified() == []
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == [file_of("b")] * 2
    assert verified() == ["a", "b"]


def test_a_stop_inside_a_batch_keeps_the_finished_answers(tmp_path):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(fail_on={2: claude_run.ClaudeFailed("limit")}))
    second = Reviewer()

    world.check(second, run="r2")

    assert len(second.calls) == 1
    assert verified() == ["a"]


@pytest.mark.parametrize("change", ["page", "code", "settings", "recheck"])
def test_changed_inputs_are_checked_again(tmp_path, change):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(findings={file_of("a"): [file_of("a")]}))
    options = {}
    if change == "page":
        world.wiki.touch("plugin/a", "en", "2026-05-05T00:00:00Z")
    elif change == "code":
        commit(world.repo, "src/app.txt", "two")
        git(world.repo, "tag", "v1.1.0")
    elif change == "settings":
        options["settings"] = claude_run.Settings(model="fable")
    else:
        options["recheck"] = True
    second = Reviewer()

    world.check(second, run="r2", **options)

    assert second.calls == [file_of("a")] * 2
    assert verified() == ["a"]


def test_editing_one_page_does_not_recheck_its_unchanged_batch_neighbours(tmp_path):
    world = World(tmp_path)
    world.check(Reviewer(findings={file_of("a"): [file_of("a"), file_of("b")]}))
    world.wiki.touch("plugin/a", "en", "2026-05-05T00:00:00Z")
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2
    assert verified() == ["a"]
    assert [f["path"] for f in result.findings] == ["plugin/b", "plugin/b"], "findings on the old text are gone"


def test_an_unreadable_state_file_is_an_error_not_a_silent_restart(tmp_path):
    world = World(tmp_path, names=("a",))
    world.reports.mkdir(parents=True)
    (world.reports / "state.json").write_text("{broken", encoding="utf-8")
    reviewer = Reviewer()

    result = world.check(reviewer)

    assert "state.json" in result.error
    assert reviewer.calls == []


# --- findings outlive the batch that raised them ---------------------------------------


def touch(world, name: str) -> None:
    world.wiki.touch(f"plugin/{name}", "en", "2026-05-05T00:00:00Z")


def verify_by_hand(world, name: str) -> None:
    """What wikijs_mark_verified records after an interactive check."""
    revision = world.wiki.pages[(f"plugin/{name}", "en")]["updatedAt"]
    history.mark_verified(
        page_path=f"plugin/{name}", locale="en", source_repo="plugin", source_ref=world.sha, page_updated_at=revision
    )


def test_a_finding_survives_when_its_batch_changes(tmp_path, one_per_batch):
    world = World(tmp_path)
    world.check(Reviewer(findings={file_of("a"): [file_of("b")]}))
    touch(world, "a")
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2
    assert verified() == ["a"]
    assert [f["path"] for f in result.findings] == ["plugin/b", "plugin/b"]


def test_findings_of_an_unfinished_batch_that_changed_still_count(tmp_path, one_per_batch):
    world = World(tmp_path)
    reviewer = Reviewer(findings={file_of("a"): [file_of("b")]}, fail_on={3: claude_run.ClaudeFailed("limit")})
    world.check(reviewer)
    touch(world, "a")

    result = world.check(Reviewer(), run="r2")

    assert verified() == ["a"]
    assert "plugin/b" in [f["path"] for f in result.findings]


def test_findings_from_before_a_stop_block_the_next_run(tmp_path, one_per_batch):
    world = World(tmp_path)
    # Calls: a, a, adjudication, then the first call for b fails.
    world.check(Reviewer(findings={file_of("a"): [file_of("b")]}, fail_on={4: claude_run.ClaudeFailed("limit")}))
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == [file_of("b")] * 2
    assert verified() == ["a"]


def test_a_withdrawal_that_failed_is_made_by_the_next_run(tmp_path, monkeypatch):
    world = World(tmp_path, names=("a",), current=("c",))
    original = history.flag_finding

    def locked(**_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history, "flag_finding", locked)
    world.check(Reviewer(findings={file_of("a"): [file_of("c")]}))
    assert "c" in verified()
    monkeypatch.setattr(history, "flag_finding", original)

    world.check(Reviewer(), run="r2")

    assert "c" not in verified()


def test_a_later_verification_by_hand_stands(tmp_path):
    world = World(tmp_path, names=("b",), current=("c",))
    world.check(Reviewer(findings={file_of("b"): [file_of("c"), file_of("b")]}))
    verify_by_hand(world, "c")

    result = world.check(Reviewer(), run="r2")

    assert verified() == ["c"], "checked directly: a later run could verify c again by itself"
    assert result.flagged == []
    assert "plugin/c" not in [f["path"] for f in result.findings], "the owner has settled it"
    assert [p.state for p in world.plan().pages if p.path == "plugin/c"] == ["current"]


def test_a_page_verified_after_its_answer_is_asked_again_if_it_still_needs_a_check(tmp_path):
    world = World(tmp_path, names=("a",))
    older = world.sha
    commit(world.repo, "src/app.txt", "two")
    git(world.repo, "tag", "v1.1.0")
    world.check(Reviewer(findings={file_of("a"): [file_of("a")]}))
    history.mark_verified(
        page_path="plugin/a", locale="en", source_repo="plugin", source_ref=older, page_updated_at=STAMP
    )
    assert world.plan().pages[0].state == "check"
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2
    assert result.marked == [("plugin/a", "en")], "neither the old finding nor the old verdict blocks"


def test_an_aborted_run_does_not_list_a_settled_finding(tmp_path, one_per_batch):
    world = World(tmp_path, names=("b",), current=("c",))
    world.check(Reviewer(findings={file_of("b"): [file_of("c")]}, fail_on={2: claude_run.ClaudeFailed("limit")}))
    verify_by_hand(world, "c")

    result = world.check(Reviewer(fail_on={1: claude_run.ClaudeFailed("limit")}), run="r2")

    assert result.findings == []


# --- answers belong to the text they were given about ----------------------------------


@pytest.mark.parametrize("already_verified", [False, True], ids=["open", "verified"])
def test_a_resumed_batch_counts_findings_on_pages_edited_since_it_started(tmp_path, one_per_batch, already_verified):
    names, current = (("a",), ("b",)) if already_verified else (("a", "b"), ())
    world = World(tmp_path, names=names, current=current)
    world.check(Reviewer(fail_on={2: claude_run.ClaudeFailed("limit")}))
    touch(world, "b")
    if already_verified:
        verify_by_hand(world, "b")
    second = Reviewer(findings={file_of("a"): [file_of("b")]})

    result = world.check(second, run="r2")

    assert "b" not in verified()
    assert "plugin/b" in [f["path"] for f in result.findings]


def test_a_resumed_batch_can_name_pages_added_since_it_started(tmp_path):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(fail_on={2: claude_run.ClaudeFailed("limit")}))
    world.wiki.pages[("plugin/new", "en")] = {"updatedAt": STAMP, "content": "n"}
    history.log_page_change(page_path="plugin/new", locale="en", source_repo="plugin", source_ref=world.sha)
    schemas = []
    reviewer = Reviewer()

    def ask(prompt, schema, cwd):
        schemas.append(schema)
        return reviewer(prompt, schema, cwd)

    world.check(ask, run="r2")

    named = schemas[0]["properties"]["findings"]["items"]["properties"]["page"]["enum"]
    assert file_of("new") in named


@pytest.mark.parametrize("verdict", ["fail", "warn"])
def test_a_doubt_from_one_run_stays_when_the_other_gave_no_verdict(tmp_path, verdict):
    world = World(tmp_path, names=("a",))
    answers = [
        {"pages": [{"page": file_of("a"), "verdict": verdict, "claims_checked": 1}]},
        {"pages": []},
    ]
    world.check(lambda prompt, schema, cwd: {**answers.pop(0), "findings": [], "undocumented": []})
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2, "a verdict from one run is no answer"
    assert verified() == []
    assert verdict in report(result)


def test_changed_records_are_not_read_by_a_newer_checker(tmp_path, monkeypatch):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(findings={file_of("a"): [file_of("a")]}))
    monkeypatch.setattr(checker, "RECORD_FORMAT", checker.RECORD_FORMAT + 1)
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2


def says(verdict: str, *files: str) -> dict:
    entries = [{"page": file, "verdict": verdict, "claims_checked": 1} for file in files]
    return {"pages": entries, "findings": [], "undocumented": []}


def test_a_doubt_from_an_unfinished_batch_keeps_its_page_open(tmp_path):
    world = World(tmp_path, names=("a", "b"))
    answers = [says("fail", file_of("a")), claude_run.ClaudeFailed("limit")]

    def first_run(prompt, schema, cwd):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.check(first_run)
    touch(world, "b")

    result = world.check(Reviewer(), run="r2")

    assert verified() == ["b"]
    assert "another run said fail" in report(result)


def changed_release(world) -> str:
    """A new release, so that a verification at the old commit leaves the pages due."""
    older = world.sha
    commit(world.repo, "src/app.txt", "two")
    git(world.repo, "tag", "v1.1.0")
    return older


def verify_at(name: str, ref: str) -> None:
    history.mark_verified(
        page_path=f"plugin/{name}", locale="en", source_repo="plugin", source_ref=ref, page_updated_at=STAMP
    )


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_a_batch_with_an_outdated_first_answer_is_asked_from_the_start(tmp_path, verdict):
    world = World(tmp_path, names=("a",))
    older = changed_release(world)
    answers = [says(verdict, file_of("a")), claude_run.ClaudeFailed("limit")]

    def first_run(prompt, schema, cwd):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.check(first_run)
    verify_at("a", older)
    second = Reviewer()

    result = world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2
    assert result.marked == [("plugin/a", "en")]


def test_a_verification_of_any_page_of_a_batch_outdates_it(tmp_path):
    world = World(tmp_path, names=("a", "b"))
    older = changed_release(world)
    answers = [says("fail", file_of("a"), file_of("b")), claude_run.ClaudeFailed("limit")]

    def first_run(prompt, schema, cwd):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.check(first_run)
    verify_at("b", older)
    second = Reviewer()

    world.check(second, run="r2")

    assert len(second.calls) == 2, "the whole batch is asked from the start"
    assert "b" in [row["page_path"].removeprefix("plugin/") for row in history.get_verified_refs()]
    newest = {row["page_path"]: row["source_ref"] for row in history.get_verified_refs()}
    assert newest["plugin/b"] != older, "checked again against the new release"


def test_a_verdict_older_than_a_verification_no_longer_counts(tmp_path):
    world = World(tmp_path, names=("a",))
    older = changed_release(world)
    world.check(lambda prompt, schema, cwd: says("fail", file_of("a")))
    verify_at("a", older)

    result = world.check(Reviewer(), run="r2")

    assert result.marked == [("plugin/a", "en")]


def test_an_interrupt_during_adjudication_still_withdraws(tmp_path):
    world = World(tmp_path, names=("a",), current=("c",))
    reviewer = Reviewer(findings={file_of("a"): [file_of("c")]}, fail_on={3: KeyboardInterrupt()})

    with pytest.raises(KeyboardInterrupt):
        world.check(reviewer)

    assert "c" not in verified()


def test_a_locked_history_does_not_swallow_an_interrupt(tmp_path, monkeypatch):
    world = World(tmp_path, names=("a",))

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def ask(prompt, schema, cwd):
        monkeypatch.setattr(history, "newest_verified_ids", locked)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.check(ask)


def test_an_unreadable_history_still_leaves_a_report(tmp_path, monkeypatch):
    world = World(tmp_path, names=("a",))
    project = world.plan()

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database disk image is malformed")

    monkeypatch.setattr(history, "newest_verified_ids", broken)

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert "malformed" in report(result)


def test_findings_of_an_unfinished_batch_withdraw_before_any_further_call(tmp_path, monkeypatch):
    """The first run could not withdraw; the second one fails before it gets to its calls."""
    world = World(tmp_path, names=("a",), current=("c",))
    original = history.flag_finding

    def locked(**_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history, "flag_finding", locked)
    world.check(Reviewer(findings={file_of("a"): [file_of("c")]}, fail_on={2: claude_run.ClaudeFailed("limit")}))
    assert "c" in verified()
    monkeypatch.setattr(history, "flag_finding", original)

    def no_clone(*args):
        raise projects.ProjectError("clone failed")

    monkeypatch.setattr(projects, "clone_at", no_clone)
    # c is still current, so the unfinished batch for a is resumed and needs the clone.
    result = world.check(Reviewer(), run="r2")

    assert result.error == "clone failed"
    assert "c" not in verified()


def test_the_report_counts_verifications_made_while_the_run_was_going(tmp_path):
    """Against a target that may not verify, nothing else reloads the verifications."""
    world = World(tmp_path, names=("a",), current=("c",))
    git(world.repo, "checkout", "-q", "-b", "side")
    side = commit(world.repo, "src/side.txt", "s")
    git(world.repo, "checkout", "-q", "main")
    history.log_page_change(page_path="plugin/a", locale="en", source_repo="plugin", source_ref=side)
    reviewer = Reviewer(findings={file_of("a"): [file_of("c")]})

    def ask(prompt, schema, cwd):
        if len(reviewer.calls) == 1:
            verify_by_hand(world, "c")
            raise claude_run.ClaudeFailed("limit")
        return reviewer(prompt, schema, cwd)

    result = world.check(ask)

    assert result.findings == []


# --- housekeeping the runs rely on -----------------------------------------------------


def test_an_unreadable_page_is_not_handed_to_the_runs(tmp_path):
    world = World(tmp_path)
    project = world.plan()
    del world.wiki.pages[("plugin/b", "en")]
    seen = []

    def ask(prompt, schema, cwd):
        asked = schema["properties"]["pages"]["items"]["properties"]["page"]["enum"]
        seen.append((asked, (cwd / file_of("b")).exists()))
        return Reviewer()(prompt, schema, cwd)

    checker.check_project(project, world.wiki, ask, world.reports / "r1")

    assert seen == [([file_of("a")], False)] * 2


@pytest.mark.parametrize("checkout", [None, "."], ids=["no-checkout", "no-target"])
def test_a_project_without_checkout_or_target_is_an_error_without_calls(tmp_path, checkout):
    path = Path(checkout) if checkout else None
    project = planner.ProjectPlan("gone", path, None, [planner.PagePlan("gone/hub", "en", "check")])
    reviewer = Reviewer()

    result = checker.check_project(project, FakeWiki(), reviewer, tmp_path / "reports" / "r1")

    assert result.error == "no usable checkout"
    assert reviewer.calls == []


def test_answers_about_text_that_is_gone_are_dropped_from_the_state(tmp_path):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer())
    history.log_page_change(page_path="plugin/a", locale="en", source_repo="plugin", source_ref=world.sha)
    touch(world, "a")

    world.check(Reviewer(fail_on={1: claude_run.ClaudeFailed("limit")}), run="r2")

    records = state.load(world.reports / "state.json", "plugin")
    assert [r["pages"] for r in records] == [{file_of("a"): "2026-05-05T00:00:00Z"}]


def test_a_doubt_about_an_older_text_does_not_block_the_new_one(tmp_path):
    world = World(tmp_path, names=("a", "b"))
    world.check(lambda prompt, schema, cwd: says("fail", file_of("a"), file_of("b")))
    touch(world, "a")

    result = world.check(Reviewer(), run="r2")

    assert result.marked == [("plugin/a", "en")]


def test_the_report_shows_notes_and_empty_sections(tmp_path):
    world = World(tmp_path, names=("a",))
    commit(world.repo, "src/app.txt", "two")
    history.log_page_change(
        page_path="plugin/a", locale="en", source_repo="plugin", source_ref=git(world.repo, "rev-parse", "HEAD")
    )
    project = world.plan()
    project.note = "git fetch failed, local state used"

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    text = report(result)
    assert "Hinweis: pages are newer than the latest release v1.0.0" in text
    assert "Hinweis: git fetch failed, local state used" in text
    assert "Keine." in text and "Nichts gemeldet." in text


def test_a_read_only_file_is_made_writable_and_removed(tmp_path, monkeypatch):
    locked = tmp_path / "object"
    locked.write_text("x", encoding="utf-8")
    locked.chmod(0o400)
    modes, real = [], os.chmod
    monkeypatch.setattr(checker.os, "chmod", lambda path, mode: modes.append(mode) or real(path, mode))

    checker._make_writable(os.unlink, str(locked), None)

    assert modes == [stat.S_IWRITE]
    assert not locked.exists()


def test_a_page_without_content_or_notes_is_checked_plainly(tmp_path):
    world = World(tmp_path, names=("a",))
    world.wiki.pages[("plugin/a", "en")]["content"] = None

    result = world.check(Reviewer())

    assert verified() == ["a"]
    assert "Hinweis" not in report(result)


# --- what may withdraw a verification --------------------------------------------------


def test_a_target_that_may_not_verify_does_not_withdraw_either(tmp_path):
    world = World(tmp_path, names=("a",), current=("c",))
    git(world.repo, "checkout", "-q", "-b", "side")
    side = commit(world.repo, "src/side.txt", "s")
    git(world.repo, "checkout", "-q", "main")
    history.log_page_change(page_path="plugin/a", locale="en", source_repo="plugin", source_ref=side)
    project = world.plan()
    assert project.target.markable is False

    result = checker.check_project(
        project, world.wiki, Reviewer(findings={file_of("a"): [file_of("c")]}), world.reports / "r1"
    )

    assert "c" in verified()
    assert result.flagged == []
    assert "plugin/c" in [f["path"] for f in result.findings]


def test_a_failed_adjudication_withdraws_the_verification_meanwhile(tmp_path):
    world = World(tmp_path, names=("a",), current=("c",))
    reviewer = Reviewer(findings={file_of("a"): [file_of("c")]}, fail_on={3: claude_run.ClaudeFailed("limit")})

    result = world.check(reviewer)

    assert "c" not in verified()
    assert "plugin/c" in report(result)
    assert result.flagged == [("plugin/c", "en")]


def test_a_finding_withdraws_the_verification_of_a_page_whose_code_changed(tmp_path):
    world = World(tmp_path, names=(), current=("c",))
    commit(world.repo, "src/app.txt", "two")
    git(world.repo, "tag", "v1.1.0")
    assert world.plan().pages[0].reason == "code changed since verification"

    result = world.check(Reviewer(findings={file_of("c"): [file_of("c")]}))

    assert verified() == []
    assert result.flagged == [("plugin/c", "en")]
    assert "Verifizierung zurückgezogen" in report(result)


# --- what an earlier run has really answered -------------------------------------------


def test_a_page_without_a_verdict_is_asked_again(tmp_path):
    world = World(tmp_path)
    world.check(Reviewer(silent=[file_of("b")]))
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == [file_of("b")] * 2
    assert verified() == ["a", "b"]


def test_an_unfinished_batch_is_not_completed_for_pages_that_need_no_check_any_more(tmp_path):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(fail_on={2: claude_run.ClaudeFailed("limit")}))
    verify_by_hand(world, "a")
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == []


def test_saving_one_project_keeps_the_answers_of_the_others(tmp_path):
    file = tmp_path / "state.json"
    state.save(file, "one", [{"n": 1}])
    state.save(file, "two", [{"n": 2}])

    assert state.load(file, "one") == [{"n": 1}]
    assert state.load(file, "two") == [{"n": 2}]


def test_changed_check_rules_ask_again(tmp_path, monkeypatch):
    world = World(tmp_path, names=("a",))
    world.check(Reviewer(findings={file_of("a"): [file_of("a")]}))
    rules = tmp_path / "rules.md"
    rules.write_text("new rules", encoding="utf-8")
    monkeypatch.setattr(checker, "SPEC", rules)
    second = Reviewer()

    world.check(second, run="r2")

    assert second.calls == [file_of("a")] * 2


def test_a_page_deleted_during_the_check_does_not_stop_the_other_marks(tmp_path):
    world = World(tmp_path)
    reviewer = Reviewer()

    def ask(prompt, schema, cwd):
        world.wiki.pages.pop(("plugin/a", "en"), None)
        return reviewer(prompt, schema, cwd)

    result = world.check(ask)

    assert result.error == ""
    assert verified() == ["b"]
    assert "`plugin/a` (en): offen (not readable" in report(result)


def test_blocked_pages_appear_in_the_report(tmp_path):
    world = World(tmp_path, names=("a",))
    project = world.plan()
    project.pages.append(planner.PagePlan("plugin/overview", "en", "blocked", "several source repositories: x, y"))
    world.wiki.pages[("plugin/overview", "en")] = {"updatedAt": STAMP, "content": "o"}

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert "`plugin/overview` (en): nicht geprüft (several source repositories: x, y)" in report(result)


def test_every_answer_is_on_disk_before_the_next_call(tmp_path):
    world = World(tmp_path, names=("a",))
    reviewer, saved = Reviewer(), []

    def ask(prompt, schema, cwd):
        file = world.reports / "r1" / "plugin.runs.json"
        saved.append(len(json.loads(file.read_text(encoding="utf-8"))) if file.exists() else 0)
        return reviewer(prompt, schema, cwd)

    world.check(ask)

    assert saved == [0, 1]


def test_the_batch_size_and_timeout_fit_the_default_runs():
    assert checker.PATHS_PER_RUN == 6
    assert claude_run.Settings().timeout == 7200


# --- nothing gets lost -----------------------------------------------------------------


@pytest.mark.parametrize("where", ["live-check", "mark"])
def test_a_wiki_or_database_error_still_leaves_a_report(tmp_path, monkeypatch, where):
    world = World(tmp_path, names=("a",))
    project = world.plan()
    if where == "live-check":
        original, reads = world.wiki.get_page_by_path, []

        def flaky(path, locale="en", **options):
            reads.append(path)
            if len(reads) > 1:
                raise WikiJsError("Request timed out")
            return original(path, locale, **options)

        monkeypatch.setattr(world.wiki, "get_page_by_path", flaky)
    else:

        def locked(**_):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(history, "mark_verified", locked)

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert result.error
    assert result.error in report(result)
    assert len(json.loads(result.report.with_suffix(".runs.json").read_text(encoding="utf-8"))) == 2


def test_an_interrupt_still_leaves_report_and_answers(tmp_path):
    world = World(tmp_path, names=("a",))

    with pytest.raises(KeyboardInterrupt):
        world.check(Reviewer(fail_on={2: KeyboardInterrupt()}))

    assert "Abgebrochen" in (world.reports / "r1" / "plugin.md").read_text(encoding="utf-8")
    saved = json.loads((world.reports / "r1" / "plugin.runs.json").read_text(encoding="utf-8"))
    assert [entry["run"] for entry in saved] == ["1"]


def test_findings_survive_a_failed_adjudication(tmp_path):
    world = World(tmp_path, names=("a",))
    item = {"item": "app:command", "category": "CLI", "source": "src/app.txt", "suggested_page": "plugin/a"}
    reviewer = Reviewer(
        findings={file_of("a"): [file_of("a")]}, undocumented=[item], fail_on={3: claude_run.ClaudeFailed("limit")}
    )

    result = world.check(reviewer)

    text = report(result)
    assert "### F1 unclear" in text and "app:command" in text
    assert "Keine." not in text


def test_one_unreadable_page_does_not_stop_the_project(tmp_path):
    world = World(tmp_path)
    project = world.plan()
    del world.wiki.pages[("plugin/b", "en")]

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert result.error == ""
    assert verified() == ["a"]
    assert "`plugin/b` (en): offen (not readable" in report(result)


def test_an_api_error_on_one_page_does_not_stop_the_project(tmp_path, monkeypatch):
    """A WikiJsError (timeout, 5xx) while fetching one page for the runs blocks that page,
    the rest of the project still finishes — not an aborted project (#44)."""
    world = World(tmp_path)
    project = world.plan()
    original = world.wiki.get_page_by_path

    def flaky(path, locale="en", **options):
        if path == "plugin/b":
            raise WikiJsError("Request timed out. Please try again.")
        return original(path, locale, **options)

    monkeypatch.setattr(world.wiki, "get_page_by_path", flaky)

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert result.error == ""
    assert verified() == ["a"]
    assert "`plugin/b` (en): offen (not readable" in report(result)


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
def test_a_failure_that_hits_every_page_is_an_error_of_the_project(tmp_path, monkeypatch, make_client):
    """An expired token or an unreachable wiki must not read as 'every page is not readable':
    that would end the project looking fine, and the run's count of failed projects
    (cli.MAX_CONSECUTIVE_FAILURES) would never trip. The errors come from a real client, so
    this is what a run sees."""
    world = World(tmp_path)
    project = world.plan()
    broken = make_client()
    monkeypatch.setattr(world.wiki, "get_page_by_path", broken.get_page_by_path)

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert result.error != ""
    assert verified() == []


@pytest.mark.parametrize(
    "make_client",
    [
        lambda: failing_client(status=403),
        lambda: failing_client(status=504),
        lambda: failing_client(error=httpx.ReadTimeout("slow")),
    ],
    ids=["forbidden-403", "gateway-timeout-504", "read-timeout"],
)
def test_a_failure_of_one_page_does_not_stop_the_project(tmp_path, monkeypatch, make_client):
    """A page the token may not read (Wiki.js grants access per path), or one so large that the
    gateway or the read times out, blocks that page only."""
    world = World(tmp_path)
    project = world.plan()
    original = world.wiki.get_page_by_path
    broken = make_client()

    def one_bad_page(path, locale="en", **options):
        if path == "plugin/b":
            return broken.get_page_by_path(path, locale, **options)
        return original(path, locale, **options)

    monkeypatch.setattr(world.wiki, "get_page_by_path", one_bad_page)

    result = checker.check_project(project, world.wiki, Reviewer(), world.reports / "r1")

    assert result.error == ""
    assert verified() == ["a"]
    assert "`plugin/b` (en): offen (not readable" in report(result)


@pytest.mark.parametrize(
    "make_bad",
    [
        lambda fp: {"pages": {file_of("a"): STAMP}, "answers": {}},  # the #44 case: no "fingerprint"
        lambda fp: {"fingerprint": fp, "answers": {}},  # no "pages"
        lambda fp: {"fingerprint": fp, "pages": {file_of("a"): STAMP}},  # no "answers"
        lambda fp: {"fingerprint": fp, "pages": [], "answers": {}},  # "pages" of the wrong type
        lambda fp: "not even a record",  # a wholly malformed entry
    ],
    ids=["no-fingerprint", "no-pages", "no-answers", "pages-not-a-dict", "not-a-dict"],
)
def test_an_incomplete_state_entry_is_outdated_not_a_crash(tmp_path, make_bad):
    """A half-written entry from a crashed run (or a hand-edited file) lacks keys the check
    reads directly. It is dropped as outdated instead of raising a KeyError the failure
    handling does not catch (#44).

    The entry carries the project's real fingerprint, so only the guard on the keys stands
    between it and the KeyError; a fingerprint that never matches would hide a missing guard.
    """
    world = World(tmp_path, names=("a",))
    fingerprint = checker._fingerprint(world.plan(), claude_run.Settings())
    world.reports.mkdir(parents=True)
    state.save(world.reports / "state.json", "plugin", [make_bad(fingerprint)])

    result = world.check(Reviewer())

    assert result.error == ""
    assert verified() == ["a"]


# --- what is recorded about the check --------------------------------------------------


def test_report_and_answers_name_the_models_and_the_effort(tmp_path):
    world = World(tmp_path, names=("a",))
    reviewer = Reviewer()

    def ask(prompt, schema, cwd):
        return claude_run.Reply(reviewer(prompt, schema, cwd), ["claude-fable-5-2"])

    result = world.check(ask)

    assert "claude-fable-5-2" in report(result) and "high" in report(result)
    assert f"Prüfer: {claude_run.Settings().model}, Aufwand high" in report(result)
    saved = json.loads(result.report.with_suffix(".runs.json").read_text(encoding="utf-8"))
    assert {(tuple(e["models"]), e["effort"]) for e in saved} == {(("claude-fable-5-2",), "high")}


def test_adjudication_can_only_answer_for_existing_findings(tmp_path):
    world = World(tmp_path, names=("a",))
    schemas = []
    reviewer = Reviewer(findings={file_of("a"): [file_of("a")]})

    def ask(prompt, schema, cwd):
        schemas.append(schema)
        return reviewer(prompt, schema, cwd)

    world.check(ask)

    assert schemas[2]["properties"]["findings"]["items"]["properties"]["id"]["enum"] == ["F1", "F2"]


def test_both_prompts_follow_the_rules_on_what_is_no_finding(tmp_path):
    """The rules exempt some claims; neither the runs nor the adjudication may overrule that."""
    world = World(tmp_path, names=("a",))
    seen = []
    reviewer = Reviewer(findings={file_of("a"): [file_of("a")]})

    def ask(prompt, schema, cwd):
        seen.append((" ".join(prompt.split()), (cwd / "spec.md").is_file()))
        return reviewer(prompt, schema, cwd)

    world.check(ask)

    (first, _), (second, _), (adjudication, has_rules) = seen
    for prompt in (first, second):
        assert 'A claim that spec.md calls no finding ("keine Fundstelle") is not reported' in prompt
        assert "does not lower the verdict" in prompt
    assert has_rules
    assert 'A finding about a claim that spec.md calls no finding ("keine Fundstelle") is "refuted"' in adjudication


def test_a_target_that_misses_page_commits_never_verifies(tmp_path):
    world = World(tmp_path, names=("a",))
    git(world.repo, "checkout", "-q", "-b", "side")
    side = commit(world.repo, "src/side.txt", "s")
    git(world.repo, "checkout", "-q", "main")
    history.log_page_change(page_path="plugin/a", locale="en", source_repo="plugin", source_ref=side)

    result = world.check(Reviewer())

    assert verified() == []
    assert "not recorded as verified" in report(result)
