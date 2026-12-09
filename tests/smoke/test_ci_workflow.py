"""Smoke: the CI workflow stays hardened and keeps auditing dependencies.

Guards the findings of issues #42 (dependency audit) and #43 (workflow
hardening: least-privilege permissions, SHA-pinned actions, no persisted
checkout credentials, a second current Python version, plugin validation)
against silent regressions.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _ci_text() -> str:
    return CI_WORKFLOW.read_text(encoding="utf-8")


def _ci_yaml() -> dict:
    return yaml.safe_load(_ci_text())


def test_ci_workflow_exists():
    assert CI_WORKFLOW.exists(), ".github/workflows/ci.yml not found"


def test_ci_runs_dependency_audit():
    """Issue #42: CI must audit dependencies (e.g. pip-audit)."""
    assert "pip-audit" in _ci_text(), "CI must run a dependency audit (pip-audit)"


def test_ci_declares_read_only_permissions():
    """Issue #43: the workflow declares least-privilege (read-only) permissions
    so the GITHUB_TOKEN cannot write to the repository."""
    data = _ci_yaml()
    perms = data.get("permissions")
    assert perms is not None, "workflow must declare a top-level permissions block"
    # every granted scope must be read-only (or none)
    assert perms.get("contents") == "read", "permissions.contents must be 'read'"
    for scope, level in perms.items():
        assert level in ("read", "none"), f"permission {scope!r} is not read-only: {level!r}"


def test_ci_actions_are_pinned_to_commit_shas():
    """Issue #43: third-party actions must be pinned to a full 40-char commit
    SHA, not a floating tag like @v7; Dependabot keeps the pins current."""
    uses = re.findall(r"uses:\s*([^\s]+)", _ci_text())
    third_party = [u for u in uses if "/" in u and not u.startswith("./")]
    assert third_party, "expected at least one third-party action"
    sha_re = re.compile(r"^[^@]+@[0-9a-f]{40}$")
    for ref in third_party:
        assert sha_re.match(ref), f"action not pinned to a 40-char commit SHA: {ref}"


def test_ci_checkout_does_not_persist_credentials():
    """Issue #43: checkout must not leave the GITHUB_TOKEN in .git/config."""
    text = _ci_text()
    checkout_count = text.count("actions/checkout@")
    persist_false = len(re.findall(r"persist-credentials:\s*false", text))
    assert persist_false >= checkout_count, (
        "every actions/checkout step must set persist-credentials: false"
    )


def test_ci_covers_a_second_current_python_version():
    """Issue #43: CI must also run on a current Python version besides 3.11."""
    versions = set(re.findall(r'python-version:\s*"?(3\.\d+)"?', _ci_text()))
    assert "3.11" in versions, "3.11 must stay covered"
    assert versions - {"3.11"}, f"CI must also cover a Python version besides 3.11, found: {versions}"


def test_ci_runs_plugin_validate():
    """Issue #43: CI must run `claude plugin validate` (non-strict for now,
    strict once the existing warnings are resolved in #49)."""
    assert "plugin validate" in _ci_text(), "CI must run claude plugin validate"


def test_ci_required_job_names_are_preserved():
    """Issue #43 names three required status checks by their job display name;
    those exact names must keep existing so the branch-protection setting stays
    valid."""
    data = _ci_yaml()
    names = {job.get("name", key) for key, job in data["jobs"].items()}
    for required in ("Smoke Tests", "Unit Tests", "Tests (Windows, Python 3.11)"):
        assert required in names, f"required status check job name missing: {required!r}"
