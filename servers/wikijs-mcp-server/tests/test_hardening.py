"""Input rules, transport rules, file permissions and report formatting."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest
from doccheck import checker, claude_run, cli, planner, projects
from tools import config, db, history, pages, private_files

DEV_ENV_FILE = config.DEV_ENV_FILE  # before any test replaces it

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# --- source repo and ref ----------------------------------------------------------------

BAD_REPOS = [".", "..", "two words", "a;b", "-x", "a/b", "$(x)", "a`b`", "a&b", "a|b", "x" * 101]
BAD_REFS = ["--output=x", "-x", "a b", "a;b", "$(x)", "a`b`", "a&b", "v1 (abc)", "x" * 201]


def _mark(repo="repo", ref="abc123"):
    return pages.mark_verified(path="a/b", locale="en", source_repo=repo, source_ref=ref, page_updated_at="t")


@pytest.mark.parametrize("repo", BAD_REPOS)
def test_source_repo_with_other_characters_is_refused(repo):
    with pytest.raises(ValueError, match="sourceRepo"):
        _mark(repo=repo)


@pytest.mark.parametrize("ref", BAD_REFS)
def test_source_ref_with_other_characters_is_refused(ref):
    with pytest.raises(ValueError, match="sourceRef"):
        _mark(ref=ref)


@pytest.mark.parametrize("ref", ["abc123", "v2.0.0", "v1.2.3-4-gabc123", "release/1.0", "1.0+build", " abc\n"])
def test_usual_refs_are_accepted(ref):
    _mark(ref=ref)
    assert history.get_verified_refs()[0]["source_ref"] == ref.strip()


class _NoCalls:
    def __getattr__(self, name):
        raise AssertionError(f"the wiki must not be called ({name})")


def test_create_page_refuses_a_bad_ref_before_writing():
    with pytest.raises(ValueError, match="sourceRef"):
        pages.create_page(
            _NoCalls(), path="a/b", title="t", content="c", description="d", locale="en", source_ref="--x"
        )


def test_update_page_refuses_a_bad_repo_before_writing():
    with pytest.raises(ValueError, match="sourceRepo"):
        pages.update_page(_NoCalls(), path="a/b", locale="en", content="c", source_repo="a;b")


def _insert_raw(repo: str, ref: str, verified: int = 1) -> None:
    """A row as an older version of the plugin could have stored it."""
    with db.db_connection() as conn, conn:
        conn.execute(
            "INSERT INTO page_history (page_path, locale, source_repo, source_ref, verified, page_updated_at)"
            " VALUES ('a/b', 'en', ?, ?, ?, 't')",
            (repo, ref, verified),
        )


def test_stored_values_that_break_the_rules_are_not_handed_out():
    _insert_raw("a;b", "--output=x")
    assert history.get_verified_refs() == []
    assert history.latest_sources() == {}
    assert history.current_sources() == {}
    entry = history.get_page_history("a/b")[0]
    assert (entry["source_repo"], entry["source_ref"]) == ("", "")


def test_stored_bad_ref_keeps_the_good_repo_name():
    _insert_raw("repo", "v2.0.0 (a809426)")
    assert history.get_verified_refs() == []
    assert history.latest_sources()[("a/b", "en")]["source_ref"] == ""
    assert history.current_sources() == {("a/b", "en"): {"repo"}}


def test_an_older_usable_entry_counts_when_the_newest_one_is_not_usable():
    _insert_raw("repo", "abc", verified=0)
    _insert_raw("owner/repo", "def", verified=0)
    assert history.latest_sources()[("a/b", "en")]["source_repo"] == "repo"


@pytest.mark.parametrize("name", ["a&b", "two words", "-x"])
def test_doc_check_refuses_a_bad_project_name(name, capsys):
    with pytest.raises(SystemExit):
        cli._arguments(["run", f"--project={name}"])
    assert "sourceRepo" in capsys.readouterr().err


# --- headless call and clone ------------------------------------------------------------


def test_headless_call_loads_no_setting_sources():
    command = claude_run.build_command("claude", {}, claude_run.Settings())
    assert command[command.index("--setting-sources") + 1] == ""


@posix_only
def test_clone_writes_links_as_plain_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    projects.git(source, "init", "--quiet")
    (source / "link").symlink_to("/etc/hostname")
    projects.git(source, "add", "link")
    projects.git(source, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")
    sha = projects.resolve_commit(source, "HEAD")
    assert sha

    projects.clone_at(source, sha, tmp_path / "clone")

    link = tmp_path / "clone" / "link"
    assert not link.is_symlink()
    assert link.read_text(encoding="utf-8") == "/etc/hostname"


# --- wiki URL and .env ------------------------------------------------------------------


@pytest.fixture
def credentials(monkeypatch, tmp_path):
    for var in ("WIKIJS_API_URL", "WIKIJS_API_TOKEN", "WIKIJS_ALLOW_HTTP"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(config, "DEV_ENV_FILE", tmp_path / "dev.env")

    def with_url(url):
        monkeypatch.setenv("WIKIJS_API_URL", url)
        monkeypatch.setenv("WIKIJS_API_TOKEN", "tok")

    return with_url


@pytest.mark.parametrize("url", ["http://wiki.example.com", "ftp://wiki.example.com", "wiki.example.com"])
def test_url_without_https_is_refused(credentials, url):
    credentials(url)
    with pytest.raises(config.MissingCredentialsError, match="https"):
        config.load_credentials()


@pytest.mark.parametrize("url", ["http://localhost:3000", "http://127.0.0.1", "http://[::1]:80", "HTTPS://w.example"])
def test_https_and_local_urls_are_accepted(credentials, url):
    credentials(url)
    assert config.load_credentials()[0] == url


def test_http_can_be_allowed_explicitly(credentials, monkeypatch):
    credentials("http://wiki.internal")
    monkeypatch.setenv("WIKIJS_ALLOW_HTTP", "1")
    assert config.load_credentials()[0] == "http://wiki.internal"


@pytest.mark.parametrize("value", ["0", "", "false", "yes"])
def test_only_the_value_1_allows_http(credentials, monkeypatch, value):
    credentials("http://wiki.internal")
    monkeypatch.setenv("WIKIJS_ALLOW_HTTP", value)
    with pytest.raises(config.MissingCredentialsError):
        config.load_credentials()


def test_allowing_http_does_not_allow_other_schemes(credentials, monkeypatch):
    credentials("ftp://wiki.internal")
    monkeypatch.setenv("WIKIJS_ALLOW_HTTP", "1")
    with pytest.raises(config.MissingCredentialsError):
        config.load_credentials()


def test_the_development_env_file_lies_in_the_server_directory():
    server_dir = Path(__file__).resolve().parents[1]
    assert (server_dir / "server.py").is_file()
    assert DEV_ENV_FILE == server_dir / ".env"


def test_env_files_are_only_read_from_named_places(credentials, monkeypatch):
    loaded = []
    monkeypatch.setattr(config, "load_dotenv", lambda dotenv_path=None, **_: loaded.append(dotenv_path))
    credentials("https://wiki.example.com")
    config.load_credentials()
    assert loaded == [config.DEV_ENV_FILE]


# --- file permissions -------------------------------------------------------------------


@posix_only
def test_env_file_is_made_private(credentials, tmp_path):
    folder = tmp_path / ".wikijs-plugin"
    folder.mkdir()
    env = folder / ".env"
    env.write_text("", encoding="utf-8")
    env.chmod(0o644)
    credentials("https://wiki.example.com")
    config.load_credentials()
    assert _mode(env) == 0o600


@posix_only
def test_history_database_is_private(isolated_db):
    isolated_db.chmod(0o644)
    history.latest_id()
    assert _mode(isolated_db) == 0o600


@posix_only
def test_plugin_folder_is_private(monkeypatch, tmp_path):
    monkeypatch.undo()  # the real get_db_path, with a throwaway home
    monkeypatch.setattr(db.Path, "home", lambda: tmp_path)
    folder = db.get_db_path().parent
    assert _mode(folder) == 0o700


@posix_only
def test_a_refused_permission_change_is_not_an_error(monkeypatch, tmp_path):
    def refuse(self, mode):
        raise PermissionError("not supported here")

    monkeypatch.setattr(Path, "chmod", refuse)
    private_files.make_private_dir(tmp_path / "folder")
    private_files.make_private_file(tmp_path / "file")


# --- report text ------------------------------------------------------------------------


def test_report_fields_stay_on_one_line_and_are_limited():
    text = checker.one_line("first\n## Heading\r\n\x1b[31m" + "x" * 2000)
    assert "\n" not in text and "\r" not in text and "\x1b" not in text
    assert len(text) <= checker.REPORT_FIELD_LIMIT


EXTRA = "x\n## EXTRA\r\n- done " + "y" * 2000


def test_no_text_in_a_report_can_start_a_section_of_its_own(tmp_path):
    finding = {key: EXTRA for key in ("section", "claim", "actual", "source", "evidence")}
    finding |= {"id": "F1", "status": "confirmed", "path": "a/b", "locale": "en", "run": 1, "severity": "fail"}
    item = {key: EXTRA for key in ("item", "category", "source", "suggested_page")}
    result = checker.ProjectResult("repo", [], [finding], [item], EXTRA, tmp_path / "r.md")
    project = planner.ProjectPlan("repo", None, None)

    text = checker.render_report(project, result, claude_run.Settings())

    assert "EXTRA" in text
    assert not [line for line in text.splitlines() if line.startswith(("## EXTRA", "- done"))]
    assert "y" * checker.REPORT_FIELD_LIMIT not in text
