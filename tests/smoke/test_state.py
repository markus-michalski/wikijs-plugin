"""Smoke: the plugin's local state lives in the user data dir, outside the repo.

wikijs-plugin is NOT stateless (the old version of this test claimed it was): the
MCP server keeps a local SQLite page-history DB (tools/db.py) and the doc-check
runner keeps a state file plus a run lock (doccheck/state.py, doccheck/lock.py,
doccheck/cli.py), and it talks REST, not GraphQL. All of that state must live
under the per-user data directory ~/.wikijs-plugin, so it survives plugin updates
and never pollutes the checked-out plugin tree.

These tests assert that property against the real path-building code, so a
regression that put the DB, the state file or the lock inside the repo (or
anywhere but ~/.wikijs-plugin) fails here.
"""
from __future__ import annotations

from pathlib import Path

from doccheck import cli, state
from tools import db

ROOT = Path(__file__).resolve().parents[2]
USER_DATA_DIR_NAME = ".wikijs-plugin"


def _under(path: Path, parent: Path) -> bool:
    """True if path is parent itself or lives somewhere beneath it (pathlib, so
    it works the same on POSIX and Windows)."""
    return path == parent or parent in path.parents


def test_db_path_resolves_under_user_data_dir_not_repo(monkeypatch, tmp_path):
    """tools/db.get_db_path() builds the SQLite DB path from Path.home(), under
    ~/.wikijs-plugin/wikijs-plugin.db, never inside the plugin checkout.

    Home is redirected to a temp dir, so the assertion needs no write to the real
    home and so a path that (wrongly) ignored home and used the repo would be
    caught: it would not follow the redirected home.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = db.get_db_path()

    assert db_path.name == "wikijs-plugin.db"
    assert _under(db_path, tmp_path / USER_DATA_DIR_NAME), (
        f"DB path {db_path} is not under the user data dir"
    )
    assert not _under(db_path, ROOT), f"DB path {db_path} leaks into the plugin repo at {ROOT}"


def test_state_and_lock_paths_resolve_under_user_data_dir_not_repo():
    """The doc-check state file and run lock live under the report root, which
    doccheck/cli.py anchors at ~/.wikijs-plugin/reports.

    checker.check_project derives the state file as report.parent.parent /
    state.FILE_NAME, and since the report is REPORT_ROOT/<timestamp>/<name>.md
    that resolves to REPORT_ROOT/state.json. The lock is REPORT_ROOT/'run.lock'
    (cli.single_run). Both are reconstructed here from the same constants the
    runtime uses, so this stays in step with the code.
    """
    report_root = cli.REPORT_ROOT
    user_data_dir = Path.home() / USER_DATA_DIR_NAME

    assert report_root == user_data_dir / "reports"

    state_file = report_root / state.FILE_NAME  # checker: report.parent.parent / FILE_NAME
    lock_file = report_root / "run.lock"         # cli: single_run(REPORT_ROOT / "run.lock")

    for path in (report_root, state_file, lock_file):
        assert _under(path, user_data_dir), f"{path} is not under {user_data_dir}"
        assert not _under(path, ROOT), f"{path} leaks into the plugin repo at {ROOT}"
