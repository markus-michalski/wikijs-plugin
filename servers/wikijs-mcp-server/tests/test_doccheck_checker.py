"""What keeps a verification trustworthy: nothing unread, nothing forgotten, nothing paid twice."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import httpx
import pytest
from doccheck import checker, claude_run, planner
from tools import history
from tools.client import WikiJsClient, WikiJsError
from tools.validation import CHARACTER_LIMIT

from tests.doccheck_helpers import STAMP, FakeWiki, commit, git, make_repo


class Reviewer:
    """Passes every page of a batch; reports the findings configured for that batch."""

    def __init__(self, findings=None, fail_on=None, undocumented=(), judge="confirmed"):
        self.findings = findings or {}
        self.fail_on = fail_on or {}
        self.undocumented = list(undocumented)
        self.judge = judge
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
            "pages": [{"page": f, "verdict": "pass", "claims_checked": 2} for f in files],
            "findings": [finding(target) for target in self.findings.get(label, [])],
            "undocumented": list(self.undocumented),
        }


def finding(page: str) -> dict:
    return {"page": page, "section": "S", "claim": "C", "actual": "A", "source": "src/app.txt", "severity": "fail"}


def file_of(name: str) -> str:
    return f"pages/en/plugin/{name}.md"


class World:
    """A released repository and wiki pages that were written, optionally verified, at its release."""

    def __init__(self, tmp_path: Path, names=("a", "b"), current=()):
        self.root = tmp_path / "projekte"
        self.reports = tmp_path / "reports"
        self.repo = make_repo(self.root, "plugin")
        git(self.repo, "tag", "v1.0.0")
        self.sha = git(self.repo, "rev-parse", "HEAD")
        self.wiki = FakeWiki({(f"plugin/{n}", "en"): n for n in (*names, *current)})
        for name in names:
            history.log_page_change(page_path=f"plugin/{name}", locale="en", source_repo="plugin", source_ref=self.sha)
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
    assert "verifiziert, aber neue Fundstelle" in report(result)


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
        options["settings"] = claude_run.Settings(model="opus")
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


# --- what is recorded about the check --------------------------------------------------


def test_report_and_answers_name_the_models_and_the_effort(tmp_path):
    world = World(tmp_path, names=("a",))
    reviewer = Reviewer()

    def ask(prompt, schema, cwd):
        return claude_run.Reply(reviewer(prompt, schema, cwd), ["claude-fable-5-2"])

    result = world.check(ask)

    assert "claude-fable-5-2" in report(result) and "max" in report(result)
    saved = json.loads(result.report.with_suffix(".runs.json").read_text(encoding="utf-8"))
    assert {(tuple(e["models"]), e["effort"]) for e in saved} == {(("claude-fable-5-2",), "max")}


def test_adjudication_can_only_answer_for_existing_findings(tmp_path):
    world = World(tmp_path, names=("a",))
    schemas = []
    reviewer = Reviewer(findings={file_of("a"): [file_of("a")]})

    def ask(prompt, schema, cwd):
        schemas.append(schema)
        return reviewer(prompt, schema, cwd)

    world.check(ask)

    assert schemas[2]["properties"]["findings"]["items"]["properties"]["id"]["enum"] == ["F1", "F2"]


def test_a_target_that_misses_page_commits_never_verifies(tmp_path):
    world = World(tmp_path, names=("a",))
    git(world.repo, "checkout", "-q", "-b", "side")
    side = commit(world.repo, "src/side.txt", "s")
    git(world.repo, "checkout", "-q", "main")
    history.log_page_change(page_path="plugin/a", locale="en", source_repo="plugin", source_ref=side)

    result = world.check(Reviewer())

    assert verified() == []
    assert "not recorded as verified" in report(result)
