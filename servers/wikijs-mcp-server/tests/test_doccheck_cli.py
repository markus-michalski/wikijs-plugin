"""The `doc-check` command line: what it selects, when it stops, what it reports."""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path

import pytest
from doccheck import checker, claude_run, cli, lock, projects
from tools import history

from tests.doccheck_helpers import FakeWiki, commit, git, make_repo, verified_once

NAMES = ("a", "b", "c", "d", "e")


class Wired:
    """Five projects, a fake wiki and a recorded stand-in for the per-project check."""

    def __init__(self, monkeypatch, tmp_path: Path) -> None:
        self.root = tmp_path / "projekte"
        self.reports = tmp_path / "reports"
        for name in NAMES:
            make_repo(self.root, name)
            history.log_page_change(page_path=f"{name}/hub", locale="en", source_repo=name, source_ref="x")
        self.wiki = FakeWiki({(f"{name}/hub", "en"): name for name in NAMES})
        self.checked: list[str] = []
        self.options: list[dict] = []
        self.errors: dict[str, str] = {}
        monkeypatch.setattr(cli, "make_client", lambda: self.wiki)
        monkeypatch.setattr(cli, "REPORT_ROOT", self.reports)
        monkeypatch.setattr(claude_run, "preflight", lambda: None)
        monkeypatch.setattr(checker, "check_project", self._check)
        monkeypatch.delenv(cli.ROOT_VARIABLE, raising=False)

    def _check(self, project, client, ask, report_dir, **options):
        self.checked.append(project.repo)
        self.options.append({**options, "ask": ask})
        error = self.errors.get(project.repo, "")
        return checker.ProjectResult(project.repo, [], [], [], error, report_dir / f"{project.repo}.md")

    def main(self, *arguments: str) -> int:
        return cli.main([*arguments, "--projects-root", str(self.root), "--no-fetch"])

    def summary(self) -> str:
        (file,) = self.reports.glob("*/summary.md")
        return file.read_text(encoding="utf-8")


@pytest.fixture
def wired(monkeypatch, tmp_path):
    return Wired(monkeypatch, tmp_path)


def test_plan_lists_the_work_and_checks_nothing(wired, capsys):
    assert wired.main("plan") == 0

    assert "a [HEAD]: 1x never verified" in capsys.readouterr().out
    assert wired.checked == []


def test_plan_names_the_pages_without_history(wired, capsys):
    wired.wiki.pages[("loose/page", "en")] = {"updatedAt": "x", "content": ""}

    wired.main("plan")

    out = capsys.readouterr().out
    assert "Pages without history, never checked:\n  loose/page (en)" in out
    assert "Projects: 5 | pages to check: 5 | current: 0 | blocked: 0 | without history: 1" in out


def verify(wired, name: str) -> None:
    history.mark_verified(
        page_path=f"{name}/hub", locale="en", source_repo=name,
        source_ref=git(wired.root / name, "rev-parse", "HEAD"),
        page_updated_at=wired.wiki.pages[(f"{name}/hub", "en")]["updatedAt"],
    )


def test_plan_shows_blocked_projects_and_target_notes(wired, capsys):
    history.log_page_change(page_path="gone/hub", locale="en", source_repo="gone", source_ref="x")
    wired.wiki.pages[("gone/hub", "en")] = {"updatedAt": "x", "content": ""}
    git(wired.root / "a", "tag", "v1.0.0")
    newer = commit(wired.root / "a", "src/app.txt", "two")
    history.log_page_change(page_path="a/hub", locale="en", source_repo="a", source_ref=newer)

    wired.main("plan")

    out = capsys.readouterr().out
    assert "gone [-]: 1x no checkout" in out
    assert "a [HEAD]: 1x never verified (pages are newer than the latest release v1.0.0)" in out


def test_run_leaves_current_projects_alone(wired, capsys):
    verify(wired, "a")

    assert wired.main("run", "--all") == 0

    assert wired.checked == ["b", "c", "d", "e"]
    assert "4 project(s) to check, reports in" in capsys.readouterr().out


def test_run_reports_progress_and_the_result_of_each_project(wired, monkeypatch, capsys):
    def with_findings(project, client, ask, report_dir, **options):
        findings = [{"status": "confirmed"}, {"status": "confirmed"}, {"status": "refuted"}]
        return checker.ProjectResult(project.repo, [], findings, [], "", report_dir / "a.md")

    monkeypatch.setattr(checker, "check_project", with_findings)

    assert wired.main("run", "--project", "a") == 0

    captured = capsys.readouterr()
    assert "[1/1] a: 1 page(s)" in captured.out
    assert "verified: 0 | still open: 1 | to confirm: 0 | findings: 3 (2 confirmed) | report:" in captured.out
    assert captured.err == ""
    assert "Kein Projekt blockiert oder ausgelassen." in wired.summary()
    assert "## Seiten ohne Verlauf\n\nKeine." in wired.summary()


def test_a_failed_run_says_that_answers_are_kept(wired, capsys):
    wired.errors["a"] = "x"

    wired.main("run", "--project", "a")

    assert "Answers already received are kept" in capsys.readouterr().err


def test_a_run_with_nothing_to_do_says_so(wired):
    verify(wired, "a")

    assert wired.main("run", "--project", "a") == 0
    assert "## Geprüfte Projekte\n\nKeine." in wired.summary()


def test_the_projects_folder_defaults_to_projekte_in_the_home_folder(wired, monkeypatch, capsys):
    home = wired.root.parent
    monkeypatch.setattr(Path, "home", lambda: home)

    assert cli.main(["plan", "--no-fetch"]) == 0
    assert "never verified" in capsys.readouterr().out


def test_run_needs_an_explicit_selection(wired):
    with pytest.raises(SystemExit):
        wired.main("run")
    assert wired.checked == []


@pytest.mark.parametrize("selection, expected", [(["--all"], list(NAMES)), (["--project", "b"], ["b"])])
def test_run_checks_the_selected_projects(wired, selection, expected):
    assert wired.main("run", *selection) == 0
    assert wired.checked == expected


def test_a_second_run_is_refused_before_it_does_anything(wired, monkeypatch, capsys):
    reached = []

    def make_client():
        reached.append("wiki")
        return wired.wiki

    monkeypatch.setattr(cli, "make_client", make_client)

    with lock.single_run(wired.reports / "run.lock"):
        assert wired.main("run", "--all") == 2

    assert (wired.checked, reached) == ([], []), "not even the plan is read"
    assert "another doc-check run" in capsys.readouterr().err
    assert wired.main("run", "--all") == 0, "free again afterwards"
    assert wired.main("run", "--all") == 0, "and after a run of its own"


def test_the_lock_is_held_while_the_plan_is_built(wired, monkeypatch):
    def make_client():
        with pytest.raises(lock.RunActive):
            with lock.single_run(wired.reports / "run.lock"):
                pass
        return wired.wiki

    monkeypatch.setattr(cli, "make_client", make_client)

    assert wired.main("run", "--all") == 0


def test_a_lock_that_cannot_be_taken_ends_the_run_with_its_reason(wired, capsys):
    wired.reports.write_text("a file, not a folder", encoding="utf-8")

    assert wired.main("run", "--all") == 2

    assert "cannot lock" in capsys.readouterr().err
    assert wired.checked == []


def test_the_plan_works_while_a_run_is_active(wired):
    with lock.single_run(wired.reports / "run.lock"):
        assert wired.main("plan") == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_report_folder_is_private(wired):
    wired.reports.mkdir()
    wired.reports.chmod(0o755)

    assert wired.main("run", "--all") == 0

    assert wired.reports.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("raised", [False, True], ids=["in-the-result", "raised"])
def test_an_error_text_stays_on_one_line_in_the_summary(wired, monkeypatch, raised):
    wired.errors["a"] = "broken\n## EXTRA"
    if raised:

        def fail(project, *args, **options):
            raise projects.ProjectError("broken\n## EXTRA")

        monkeypatch.setattr(checker, "check_project", fail)

    assert wired.main("run", "--all") == 1

    assert "broken ## EXTRA" in wired.summary()
    assert "\n## EXTRA" not in wired.summary()


def test_pages_waiting_for_confirmation_are_counted_apart_from_open_ones(wired, monkeypatch, capsys):
    def waiting(project, client, ask, report_dir, **options):
        result = checker.ProjectResult(project.repo, [], [], [], "", report_dir / "a.md")
        result.unconfirmed = {("a/hub", "en"): "t"}
        return result

    monkeypatch.setattr(checker, "check_project", waiting)

    assert wired.main("run", "--project", "a") == 0

    expected = "verified: 0 | still open: 0 | to confirm: 1 |"
    assert expected in capsys.readouterr().out
    assert expected in wired.summary()


def test_an_unknown_project_name_is_an_error(wired, capsys):
    assert wired.main("run", "--project", "nope") == 2
    assert "nope" in capsys.readouterr().err
    assert wired.checked == []


def test_one_failed_project_does_not_stop_the_others(wired, capsys):
    wired.errors["a"] = "checkout broken"

    assert wired.main("run", "--all") == 1

    assert wired.checked == list(NAMES)
    assert "checkout broken" in capsys.readouterr().err
    assert "checkout broken" in wired.summary()


def test_failures_in_a_row_stop_the_run(wired, capsys):
    wired.errors.update({name: "usage limit" for name in NAMES})

    assert wired.main("run", "--all") == 1

    assert wired.checked == ["a", "b", "c"]
    assert "3 failed projects in a row" in capsys.readouterr().err


def test_a_success_resets_the_failure_count(wired):
    wired.errors.update({"a": "x", "b": "x", "d": "x"})

    wired.main("run", "--all")

    assert wired.checked == list(NAMES), "without the reset the run would end at d"


def test_the_summary_names_the_projects_a_stopped_run_never_reached(wired):
    wired.errors.update({name: "usage limit" for name in NAMES})

    wired.main("run", "--all")

    open_part = wired.summary().split("## Nicht geprüft")[1]
    assert "- d: nicht begonnen" in open_part and "- e: nicht begonnen" in open_part
    assert "Kein Projekt" not in open_part


def test_the_summary_names_the_interrupted_project(wired, monkeypatch):
    def interrupted(project, *args, **options):
        raise KeyboardInterrupt

    monkeypatch.setattr(checker, "check_project", interrupted)

    assert wired.main("run", "--all") == 130

    open_part = wired.summary().split("## Nicht geprüft")[1]
    assert "- a: unterbrochen" in open_part and "- b: nicht begonnen" in open_part


def test_run_shows_unmapped_pages_and_fetch_notes(wired, monkeypatch, capsys):
    wired.wiki.pages[("loose/page", "en")] = {"updatedAt": "x", "content": ""}
    monkeypatch.setattr(projects, "fetch", lambda repo: "git fetch failed, local state used")

    cli.main(["run", "--project", "a", "--projects-root", str(wired.root)])

    out = capsys.readouterr().out
    assert "1 page(s) without history" in out
    assert "Note a: git fetch failed" in out


def test_the_projects_folder_may_be_set_in_the_env_file(wired, monkeypatch, capsys):
    """make_client() loads ~/.wikijs-plugin/.env, so the folder is read after it."""

    def client_that_loads_the_env_file():
        monkeypatch.setenv(cli.ROOT_VARIABLE, str(wired.root))
        return wired.wiki

    monkeypatch.setattr(cli, "make_client", client_that_loads_the_env_file)
    monkeypatch.setattr(Path, "home", lambda: wired.root / "no-home")

    assert cli.main(["plan", "--no-fetch"]) == 0
    assert "a [HEAD]: 1x never verified" in capsys.readouterr().out


def test_an_error_escaping_a_check_counts_as_a_failure(wired, monkeypatch):
    def broken(project, *args, **options):
        wired.checked.append(project.repo)
        raise OSError("disk full")

    monkeypatch.setattr(checker, "check_project", broken)

    assert wired.main("run", "--all") == 1
    assert wired.checked == ["a", "b", "c"]
    assert "disk full" in wired.summary()


def test_blocked_and_unmapped_pages_are_reported(wired, capsys):
    history.log_page_change(page_path="gone/hub", locale="en", source_repo="gone", source_ref="x")
    wired.wiki.pages[("gone/hub", "en")] = {"updatedAt": "x", "content": ""}
    wired.wiki.pages[("loose/page", "en")] = {"updatedAt": "x", "content": ""}

    assert wired.main("run", "--all") == 0

    assert "Not checked gone: 1x no checkout" in capsys.readouterr().out
    assert "gone: 1x no checkout" in wired.summary()
    assert "`loose/page` (en)" in wired.summary()


def test_naming_a_blocked_project_is_a_failure(wired, capsys):
    history.log_page_change(page_path="gone/hub", locale="en", source_repo="gone", source_ref="x")
    wired.wiki.pages[("gone/hub", "en")] = {"updatedAt": "x", "content": ""}

    assert wired.main("run", "--project", "gone") == 1
    assert "no checkout" in capsys.readouterr().out


def test_model_effort_timeout_and_recheck_reach_the_check(wired):
    wired.main("run", "--project", "a", "--model", "opus", "--effort", "xhigh", "--timeout", "60", "--recheck")

    (options,) = wired.options
    expected = claude_run.Settings(model="opus", effort="xhigh", timeout=60)
    assert options["settings"] == expected
    assert options["ask"].keywords["settings"] == expected
    assert options["recheck"] is True


def test_without_options_the_default_settings_apply(wired):
    wired.main("run", "--project", "a")

    (options,) = wired.options
    assert options["settings"] == claude_run.Settings(model="opus", effort="high")
    assert options["recheck"] is False


def test_a_mistyped_effort_is_rejected(wired):
    with pytest.raises(SystemExit):
        wired.main("run", "--all", "--effort", "hgih")
    assert wired.checked == []


@pytest.mark.parametrize("arguments, fetched", [([], list(NAMES)), (["--no-fetch"], [])])
def test_fetch_happens_unless_switched_off(wired, monkeypatch, arguments, fetched):
    seen = []
    monkeypatch.setattr(projects, "fetch", lambda repo: seen.append(repo.name) or "")

    cli.main(["plan", "--projects-root", str(wired.root), *arguments])

    assert seen == fetched


def test_a_failed_fetch_is_shown_even_for_current_pages(wired, monkeypatch, capsys):
    repo = wired.root / "a"
    history.mark_verified(
        page_path="a/hub", locale="en", source_repo="a", source_ref=git(repo, "rev-parse", "HEAD"),
        page_updated_at=wired.wiki.pages[("a/hub", "en")]["updatedAt"],
    )
    monkeypatch.setattr(projects, "fetch", lambda repo: "git fetch failed, local state used")

    cli.main(["plan", "--projects-root", str(wired.root), "--project", "a"])

    assert "a [HEAD]: current (git fetch failed" in capsys.readouterr().out


def test_a_missing_projects_folder_is_an_error(wired, tmp_path, capsys):
    assert cli.main(["plan", "--projects-root", str(tmp_path / "nowhere")]) == 2
    assert cli.ROOT_VARIABLE in capsys.readouterr().err


def test_the_projects_folder_can_come_from_the_environment(wired, monkeypatch, capsys):
    monkeypatch.setenv(cli.ROOT_VARIABLE, str(wired.root))

    assert cli.main(["plan", "--no-fetch"]) == 0
    assert "never verified" in capsys.readouterr().out


def test_an_unusable_claude_stops_before_any_check(wired, monkeypatch, capsys):
    def outdated():
        raise claude_run.ClaudeFailed("this Claude Code version lacks --safe-mode; update it")

    monkeypatch.setattr(claude_run, "preflight", outdated)

    assert wired.main("run", "--all") == 2
    assert "--safe-mode" in capsys.readouterr().err
    assert wired.checked == []


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be raised this way on Windows")
def test_a_termination_ends_like_an_interrupt(wired, monkeypatch, capsys):
    def terminated(project, *args, **options):
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("the signal must interrupt the check")

    monkeypatch.setattr(checker, "check_project", terminated)
    before = signal.getsignal(signal.SIGTERM)

    assert wired.main("run", "--all") == 130
    assert "Interrupted" in capsys.readouterr().err
    assert wired.summary()
    assert signal.getsignal(signal.SIGTERM) == before


FAKE_CLAUDE = """#!{python}
import json, os, sys
from pathlib import Path

if "--help" in sys.argv:
    print({help!r})
    sys.exit(0)
schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
files = schema["properties"]["pages"]["items"]["properties"]["page"]["enum"]
assert Path("repo/src/app.txt").is_file() and all(Path(f).is_file() for f in files)
with open({log!r}, "a", encoding="utf-8") as log:
    log.write(json.dumps({{"argv": sys.argv[1:], "env": sorted(os.environ), "prompt": sys.stdin.read()}}) + "\\n")
answer = {{"pages": [{{"page": f, "verdict": "pass", "claims_checked": 1}} for f in files],
          "findings": [], "undocumented": []}}
print(json.dumps({{"is_error": False, "structured_output": answer, "modelUsage": {{"claude-fable-5-2": {{}}}}}}))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script as claude")
def test_a_whole_run_from_command_line_to_verified_page(monkeypatch, tmp_path):
    root = tmp_path / "projekte"
    origin = make_repo(tmp_path / "origin", "plugin")
    root.mkdir()
    git(root, "clone", "-q", str(origin), "plugin")
    released = commit(origin, "src/app.txt", "released")
    git(origin, "tag", "v1.0.0")
    history.log_page_change(page_path="plugin/hub", locale="en", source_repo="plugin", source_ref="x")
    verified_once("plugin/hub", "en", "plugin", "x")
    wiki = FakeWiki({("plugin/hub", "en"): "Hello"})
    log = tmp_path / "calls.jsonl"
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    help_text = " ".join(claude_run._FLAGS)
    fake.write_text(FAKE_CLAUDE.format(python=sys.executable, help=help_text, log=str(log)), encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("WIKIJS_API_TOKEN", "wiki-test")
    monkeypatch.setattr(cli, "make_client", lambda: wiki)
    monkeypatch.setattr(cli, "REPORT_ROOT", tmp_path / "reports")

    assert cli.main(["run", "--all", "--projects-root", str(root)]) == 0

    (row,) = history.get_verified_refs()
    assert row["source_ref"] == released, "the release exists only after the fetch"
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    for call in calls:
        assert call["argv"][call["argv"].index("--model") + 1] == "opus"
        assert not {"ANTHROPIC_API_KEY", "WIKIJS_API_TOKEN"} & set(call["env"])
        assert "pages/en/plugin/hub.md" in call["prompt"]
    (report,) = (tmp_path / "reports").glob("*/plugin.md")
    assert "claude-fable-5-2" in report.read_text(encoding="utf-8")
