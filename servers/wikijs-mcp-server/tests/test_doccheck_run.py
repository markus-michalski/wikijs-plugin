"""The locked-down Claude call and the double check that marks pages verified."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from doccheck import checker, claude_run, planner
from tools import history

from tests.doccheck_helpers import FakeWiki, git, make_repo, verified_once


def completed(stdout: str, returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def answer(structured, **extra) -> str:
    return json.dumps({"is_error": False, "subtype": "success", "structured_output": structured, **extra})


# --- the Claude call -----------------------------------------------------------------


def test_the_command_leaves_claude_only_read_access():
    command = claude_run.build_command("claude", {"type": "object"}, claude_run.Settings())

    assert command[:2] == ["claude", "-p"]
    for flag in ("--safe-mode", "--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in command
    assert command[command.index("--tools") + 1] == "Read,Grep,Glob"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--model") + 1] == "opus"
    assert command[command.index("--effort") + 1] == "high"
    assert json.loads(command[command.index("--json-schema") + 1]) == {"type": "object"}
    for forbidden in ("--mcp-config", "--add-dir", "--allowedTools", "--dangerously-skip-permissions"):
        assert forbidden not in command
    assert "--fallback-model" not in command, "a weaker model must never answer silently"


def test_the_environment_drops_session_variables_and_the_api_key():
    env = claude_run.clean_env(
        {
            "PATH": "/bin",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_SESSION_ID": "x",
            "ANTHROPIC_API_KEY": "sk",
            "CLAUDE_CONFIG_DIR": "/c",
            "CLAUDE_CODE_OAUTH_TOKEN": "t",
            "WIKIJS_API_TOKEN": "wiki",
        }
    )

    assert env == {"PATH": "/bin", "CLAUDE_CONFIG_DIR": "/c", "CLAUDE_CODE_OAUTH_TOKEN": "t"}


def test_the_environment_drops_every_api_setting_and_keeps_git_bash():
    env = claude_run.clean_env(
        {
            "ANTHROPIC_AUTH_TOKEN": "a",
            "ANTHROPIC_BASE_URL": "b",
            "ANTHROPIC_DEFAULT_FABLE_MODEL": "c",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "WIKIJS_SITE_ID": "s",
            "CLAUDE_CODE_GIT_BASH_PATH": "C:/git/bash.exe",
        }
    )

    assert env == {"CLAUDE_CODE_GIT_BASH_PATH": "C:/git/bash.exe"}


def test_ask_sends_the_prompt_on_stdin_and_returns_the_structured_answer(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk")
    monkeypatch.setenv("WIKIJS_API_TOKEN", "wiki")

    def run(command, **options):
        seen.update(options, command=command)
        return completed(answer({"ok": 1}, modelUsage={"claude-fable-5-2": {}, "claude-haiku-5-5": {}}))

    result = claude_run.ask("PROMPT", {}, tmp_path, claude_run.Settings(), run=run, executable="claude")

    assert result == {"ok": 1}
    assert result.models == ["claude-fable-5-2", "claude-haiku-5-5"]
    assert not {"ANTHROPIC_API_KEY", "WIKIJS_API_TOKEN"} & set(seen["env"])
    assert "PATH" in seen["env"]
    assert seen["input"] == "PROMPT"
    assert seen["cwd"] == tmp_path
    assert "PROMPT" not in seen["command"]
    assert seen["timeout"] == claude_run.Settings().timeout


@pytest.mark.parametrize(
    "outcome",
    [
        completed("", 1, "usage limit reached"),
        completed("not json"),
        completed(json.dumps({"is_error": True, "result": "limit"})),
        completed(json.dumps({"is_error": False, "result": "no structure"})),
        subprocess.TimeoutExpired("claude", 1),
        OSError("missing"),
    ],
    ids=["exit", "garbage", "api-error", "unstructured", "timeout", "oserror"],
)
def test_every_failed_call_raises(tmp_path, outcome):
    def run(command, **options):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with pytest.raises(claude_run.ClaudeFailed):
        claude_run.ask("p", {}, tmp_path, claude_run.Settings(), run=run, executable="claude")


@pytest.mark.parametrize(
    "outcome, reason",
    [
        (completed(answer({"ok": 1}), 1, "boom"), "boom"),
        (completed(json.dumps({"is_error": True, "structured_output": {}, "result": "quota"})), "quota"),
        (completed("raw output", 1), "raw output"),
        (completed("[1]", 1, "from stderr"), "from stderr"),
    ],
    ids=["exit-despite-answer", "error-despite-answer", "stdout-only", "not-an-object"],
)
def test_a_failed_call_says_why(tmp_path, outcome, reason):
    with pytest.raises(claude_run.ClaudeFailed, match=reason):
        claude_run.ask(
            "p", {}, tmp_path, claude_run.Settings(), run=lambda command, **options: outcome, executable="claude"
        )


def test_the_reason_is_claudes_message_not_the_raw_output(tmp_path):
    """A real failure answer carries its message far behind other fields, next to noise on stderr."""
    stdout = json.dumps({"is_error": True, "padding": "x" * 900, "result": "usage limit reached"})
    outcome = completed(stdout, 1, "unrelated warning on stderr")

    with pytest.raises(claude_run.ClaudeFailed, match="usage limit reached"):
        claude_run.ask(
            "p", {}, tmp_path, claude_run.Settings(), run=lambda command, **options: outcome, executable="claude"
        )


def test_an_answer_without_model_usage_names_no_model(tmp_path):
    result = claude_run.ask(
        "p", {}, tmp_path, claude_run.Settings(), run=lambda command, **o: completed(answer({})), executable="claude"
    )

    assert result.models == []


@pytest.mark.parametrize(
    "platform, executable, size",
    [("linux", "claude.cmd", 400), ("win32", "claude.exe", 400), ("win32", "claude.cmd", 1)],
    ids=["not-windows", "native", "short"],
)
def test_other_long_or_short_commands_are_run(tmp_path, monkeypatch, platform, executable, size):
    monkeypatch.setattr(claude_run.sys, "platform", platform)
    schema = {"enum": ["pages/de/some/long/page.md"] * size}

    result = claude_run.ask(
        "p", schema, tmp_path, claude_run.Settings(), run=lambda c, **o: completed(answer({})), executable=executable
    )

    assert result == {}


def test_the_preflight_looks_for_claude_itself(monkeypatch):
    monkeypatch.setattr(claude_run, "find_executable", lambda: "/found/claude")
    commands = []

    def run(command, **options):
        commands.append(command)
        return completed(" ".join(claude_run._FLAGS))

    claude_run.preflight(run=run)

    assert commands == [["/found/claude", "--help"]]


def test_a_missing_claude_executable_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_run.shutil, "which", lambda name: None)

    with pytest.raises(claude_run.ClaudeFailed, match="not found"):
        claude_run.ask("p", {}, tmp_path, claude_run.Settings())


@pytest.mark.parametrize(
    "platform, expected", [("win32", "C:/native/claude.exe"), ("linux", "C:/npm/claude.cmd")]
)
def test_windows_prefers_the_native_executable(monkeypatch, platform, expected):
    found = {"claude.exe": "C:/native/claude.exe", "claude": "C:/npm/claude.cmd"}
    monkeypatch.setattr(claude_run.sys, "platform", platform)
    monkeypatch.setattr(claude_run.shutil, "which", found.get)

    assert claude_run.find_executable() == expected


def test_a_windows_shim_is_not_given_a_too_long_command(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_run.sys, "platform", "win32")
    schema = {"enum": ["pages/de/some/long/page.md"] * 400}
    calls = []

    with pytest.raises(claude_run.ClaudeFailed, match="native"):
        claude_run.ask(
            "p", schema, tmp_path, claude_run.Settings(), run=calls.append, executable="C:/npm/claude.cmd"
        )
    assert calls == []


def test_the_preflight_accepts_a_claude_with_all_options():
    commands = []

    def run(command, **options):
        commands.append(command)
        return completed(" ".join(claude_run._FLAGS))

    claude_run.preflight("/given/claude", run=run)

    assert commands == [["/given/claude", "--help"]], "a given executable is not looked up again"


def test_the_preflight_names_the_missing_option():
    help_text = " ".join(flag for flag in claude_run._FLAGS if flag != "--safe-mode")

    with pytest.raises(claude_run.ClaudeFailed, match="--safe-mode"):
        claude_run.preflight("claude", run=lambda command, **options: completed(help_text))


@pytest.mark.parametrize(
    "outcome",
    [completed(" ".join(claude_run._FLAGS), 1), subprocess.TimeoutExpired("claude", 1), OSError("missing")],
    ids=["exit", "timeout", "oserror"],
)
def test_a_claude_that_does_not_start_fails_the_preflight(outcome):
    def run(command, **options):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with pytest.raises(claude_run.ClaudeFailed, match="did not start|working --help"):
        claude_run.preflight("claude", run=run)


def test_the_preflight_does_not_pass_secrets_on(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk")
    monkeypatch.setenv("WIKIJS_API_TOKEN", "wiki")
    seen = {}

    def run(command, **options):
        seen.update(options)
        return completed(" ".join(claude_run._FLAGS))

    claude_run.preflight("claude", run=run)

    assert not {"ANTHROPIC_API_KEY", "WIKIJS_API_TOKEN"} & set(seen["env"])


def test_the_preflight_checks_every_option_the_command_uses():
    command = claude_run.build_command("claude", {}, claude_run.Settings())

    assert {part for part in command if part.startswith("--")} == set(claude_run._FLAGS)


# --- the double check ----------------------------------------------------------------

PAGES = {("plugin/hub", "de"): "Hallo", ("plugin/hub", "en"): "Hello"}


def page_file(path: str, locale: str) -> str:
    return f"pages/{locale}/{path}.md"


def verdicts(*entries, findings=(), undocumented=()):
    return {
        "pages": [
            {"page": page_file(path, locale), "verdict": verdict, "claims_checked": checked}
            for path, locale, verdict, checked in entries
        ],
        "findings": list(findings),
        "undocumented": list(undocumented),
    }


ALL_PASS = verdicts(("plugin/hub", "de", "pass", 3), ("plugin/hub", "en", "pass", 3))


def finding(locale="de", severity="fail", claim="X"):
    return {
        "page": page_file("plugin/hub", locale),
        "section": "Config",
        "claim": claim,
        "actual": "Y",
        "source": "src/app.txt",
        "severity": severity,
    }


class Script:
    """Replays prepared Claude answers and keeps what each call could see."""

    def __init__(self, *answers, on_call=None):
        self.answers = list(answers)
        self.calls: list[dict] = []
        self.on_call = on_call

    def __call__(self, prompt: str, schema: dict, cwd: Path) -> dict:
        files = {p.relative_to(cwd).as_posix(): p for p in cwd.rglob("*") if p.is_file()}
        self.calls.append(
            {
                "prompt": prompt,
                "schema": schema,
                "cwd": cwd,
                "files": sorted(f for f in files if "/.git/" not in f),
                "source": files["repo/src/app.txt"].read_text(encoding="utf-8"),
                "page": files["pages/de/plugin/hub.md"].read_text(encoding="utf-8"),
            }
        )
        if self.on_call:
            self.on_call(len(self.calls))
        result = self.answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "projekte"
    repo = make_repo(root, "plugin")
    git(repo, "tag", "v1.0.0")
    sha = git(repo, "rev-parse", "HEAD")
    for locale in ("de", "en"):
        history.log_page_change(page_path="plugin/hub", locale=locale, source_repo="plugin", source_ref=sha)
        verified_once("plugin/hub", locale, "plugin", sha)
    wiki = FakeWiki(PAGES)
    (project,) = planner.build_plan(planner.list_all_pages(wiki), root, client=wiki, fetch=False).projects
    return project, wiki, repo, sha, tmp_path / "reports"


def verified_locales() -> list[str]:
    return [row["locale"] for row in history.get_verified_refs()]


def run_check(setup, script):
    project, wiki, _, _, reports = setup
    return checker.check_project(project, wiki, script, reports)


def test_pages_both_runs_pass_are_marked_verified(setup):
    script = Script(ALL_PASS, ALL_PASS)

    result = run_check(setup, script)

    sha = setup[3]
    assert verified_locales() == ["de", "en"]
    assert {row["source_ref"] for row in history.get_verified_refs()} == {sha}
    assert {row["page_updated_at"] for row in history.get_verified_refs()} == {"2026-01-01T00:00:00Z"}
    assert result.error == ""
    assert len(script.calls) == 2, "no findings, so no third run"


def test_both_runs_get_the_same_blind_task_over_a_fresh_clone(setup):
    repo = setup[2]
    (repo / "src" / "app.txt").write_text("uncommitted", encoding="utf-8")
    script = Script(ALL_PASS, ALL_PASS)

    run_check(setup, script)

    first, second = script.calls
    assert first["prompt"] == second["prompt"]
    assert first["source"] == "one", "the checked code is the commit, not the working tree"
    assert first["page"] == "Hallo"
    assert {"spec.md", "pages/de/plugin/hub.md", "pages/en/plugin/hub.md"} <= set(first["files"])
    assert not first["cwd"].exists(), "the working directory is removed afterwards"
    for locale in ("de", "en"):
        assert f"pages/{locale}/plugin/hub.md" in first["prompt"]


@pytest.mark.parametrize(
    "second",
    [
        verdicts(("plugin/hub", "de", "warn", 3), ("plugin/hub", "en", "pass", 3)),
        verdicts(("plugin/hub", "de", "fail", 3), ("plugin/hub", "en", "pass", 3)),
        verdicts(("plugin/hub", "de", "pass", 0), ("plugin/hub", "en", "pass", 3)),
        verdicts(("plugin/hub", "en", "pass", 3)),
        verdicts(("plugin/hub", "de", "pass", 3), ("plugin/hub", "de", "fail", 3), ("plugin/hub", "en", "pass", 3)),
    ],
    ids=["warn", "fail", "nothing-checked", "page-skipped", "contradicting-entries"],
)
def test_one_doubt_in_one_run_keeps_a_page_unverified(setup, second):
    run_check(setup, Script(ALL_PASS, second))

    assert verified_locales() == ["en"]


def test_a_pass_with_a_finding_for_the_page_does_not_count(setup):
    contradicting = verdicts(*[("plugin/hub", loc, "pass", 3) for loc in ("de", "en")], findings=[finding("de")])
    adjudication = {"findings": [{"id": "F1", "verdict": "refuted", "evidence": "e"}]}

    result = run_check(setup, Script(contradicting, ALL_PASS, adjudication))

    assert verified_locales() == ["en"], "refuted or not, a disputed page is not verified"
    assert result.findings[0]["status"] == "refuted"


def test_findings_of_both_runs_are_adjudicated_by_a_third(setup):
    failing = verdicts(("plugin/hub", "de", "fail", 3), ("plugin/hub", "en", "pass", 3), findings=[finding("de")])
    second = [finding("de", claim="Z")]
    other = verdicts(("plugin/hub", "de", "fail", 3), ("plugin/hub", "en", "pass", 3), findings=second)
    adjudication = {"findings": [{"id": "F1", "verdict": "confirmed", "evidence": "line 3"}]}
    script = Script(failing, other, adjudication)

    result = run_check(setup, script)

    assert [(f["id"], f["claim"], f["run"], f["status"]) for f in result.findings] == [
        ("F1", "X", 1, "confirmed"),
        ("F2", "Z", 2, "unclear"),
    ]
    assert '"F2"' in script.calls[2]["prompt"]


@pytest.mark.parametrize("failing_call", [1, 2, 3])
def test_a_failed_run_marks_nothing_and_is_reported(setup, failing_call):
    dirty = verdicts(("plugin/hub", "de", "fail", 1), ("plugin/hub", "en", "pass", 1), findings=[finding()])
    answers = [dirty, ALL_PASS, {"findings": []}]
    answers[failing_call - 1] = claude_run.ClaudeFailed("limit")

    result = run_check(setup, Script(*answers))

    assert verified_locales() == []
    assert "limit" in result.error
    assert "limit" in result.report.read_text(encoding="utf-8")


def test_a_page_edited_during_the_check_is_not_marked(setup):
    wiki = setup[1]

    result = run_check(
        setup,
        Script(ALL_PASS, ALL_PASS, on_call=lambda n: wiki.touch("plugin/hub", "de", "2026-03-03T00:00:00Z")),
    )

    assert verified_locales() == ["en"]
    assert "changed during the check" in result.report.read_text(encoding="utf-8")


def test_answers_can_only_name_the_files_that_exist(setup):
    """A model that invents its own spelling of a page would make it unmatchable."""
    finding_on_de = verdicts(("plugin/hub", "en", "pass", 1), findings=[finding("de")])
    script = Script(finding_on_de, ALL_PASS, {"findings": []})

    run_check(setup, script)

    properties = script.calls[0]["schema"]["properties"]
    both = ["pages/de/plugin/hub.md", "pages/en/plugin/hub.md"]
    assert properties["pages"]["items"]["properties"]["page"]["enum"] == both
    assert properties["findings"]["items"]["properties"]["page"]["enum"] == both


def test_batch_verdicts_are_limited_to_the_batch_but_findings_are_not(setup):
    project = setup[0]
    project.pages[0].state = "current"
    script = Script(verdicts(("plugin/hub", "en", "pass", 1)), verdicts(("plugin/hub", "en", "pass", 1)))

    run_check(setup, script)

    properties = script.calls[0]["schema"]["properties"]
    assert properties["pages"]["items"]["properties"]["page"]["enum"] == ["pages/en/plugin/hub.md"]
    assert len(properties["findings"]["items"]["properties"]["page"]["enum"]) == 2


def test_the_report_says_why_a_page_stayed_open(setup):
    second = verdicts(("plugin/hub", "de", "warn", 3))

    result = run_check(setup, Script(ALL_PASS, second))

    text = result.report.read_text(encoding="utf-8")
    assert "`plugin/hub` (de): offen (Lauf 1: pass, Lauf 2: warn)" in text
    assert "`plugin/hub` (en): offen (Lauf 1: pass, Lauf 2: kein Urteil)" in text


def test_the_raw_answers_are_kept_next_to_the_report(setup):
    result = run_check(setup, Script(ALL_PASS, claude_run.ClaudeFailed("limit")))

    saved = json.loads(result.report.with_suffix(".runs.json").read_text(encoding="utf-8"))
    assert [entry["answer"] for entry in saved] == [ALL_PASS]
    assert saved[0]["pages"] == ["pages/de/plugin/hub.md", "pages/en/plugin/hub.md"]


def test_findings_are_listed_by_page_with_confirmed_ones_first(setup):
    first = verdicts(("plugin/hub", "en", "fail", 1), findings=[finding("en", claim="E"), finding("de", claim="D1")])
    second = verdicts(("plugin/hub", "en", "fail", 1), findings=[finding("de", claim="D2")])
    adjudication = {"findings": [{"id": "F3", "verdict": "confirmed", "evidence": "e"}]}

    result = run_check(setup, Script(first, second, adjudication))

    text = result.report.read_text(encoding="utf-8")
    assert text.index("### F3 ") < text.index("### F2 ") < text.index("### F1 ")


def test_large_projects_are_checked_in_batches_that_see_every_page(setup, tmp_path):
    root = tmp_path / "many"
    make_repo(root, "plugin")
    names = [f"plugin/p{n:02}" for n in range(checker.PATHS_PER_RUN + 1)]
    for name in names:
        history.log_page_change(page_path=name, locale="en", source_repo="plugin", source_ref="x")
        verified_once(name, "en", "plugin", "x")
    wiki = FakeWiki({(name, "en"): name for name in names})
    listing = planner.list_all_pages(wiki)
    (project,) = planner.build_plan(listing, root, client=wiki, fetch=False, only=["plugin"]).projects
    seen = []

    def ask(prompt, schema, cwd):
        seen.append(len(list((cwd / "pages").rglob("*.md"))))
        listed = [n for n in names if f"- pages/en/{n}.md" in prompt]
        return verdicts(*[(n, "en", "pass", 1) for n in listed])

    checker.check_project(project, wiki, ask, tmp_path / "r")

    assert seen == [len(names)] * 4
    assert len([r for r in history.get_verified_refs() if r["page_path"] in names]) == len(names)


def test_the_report_names_findings_and_undocumented_items(setup):
    item = {"item": "app:command", "category": "CLI", "source": "src/app.txt", "suggested_page": "plugin/hub"}
    failing = verdicts(
        ("plugin/hub", "de", "fail", 3), ("plugin/hub", "en", "pass", 3), findings=[finding()], undocumented=[item]
    )
    adjudication = {"findings": [{"id": "F1", "verdict": "confirmed", "evidence": "line 3"}]}

    result = run_check(setup, Script(failing, ALL_PASS, adjudication))

    text = result.report.read_text(encoding="utf-8")
    for expected in ("plugin", "v1.0.0", "confirmed", "Config", "X", "Y", "src/app.txt", "line 3", "app:command"):
        assert expected in text
