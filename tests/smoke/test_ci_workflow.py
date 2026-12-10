"""Smoke: the CI workflow stays hardened and keeps auditing dependencies.

Guards the findings of issues #42 (dependency audit) and #43 (workflow
hardening: least-privilege permissions, SHA-pinned actions, no persisted
checkout credentials, a second current Python version, plugin validation)
against silent regressions. Assertions run on the parsed YAML steps, so a
comment or a step name cannot satisfy them.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

REQUIRED_CHECK_NAMES = ("Smoke Tests", "Unit Tests", "Tests (Windows, Python 3.11)")
SHA_REF = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _ci_text() -> str:
    return CI_WORKFLOW.read_text(encoding="utf-8")


def _ci_yaml() -> dict:
    return yaml.safe_load(_ci_text())


def _steps(job: dict) -> list[dict]:
    return job.get("steps", [])


def _run_commands(job: dict) -> list[str]:
    return [step["run"] for step in _steps(job) if "run" in step]


def _all_run_commands() -> list[str]:
    return [cmd for job in _ci_yaml()["jobs"].values() for cmd in _run_commands(job)]


def _job_python_versions(job: dict) -> set[str]:
    return {
        str(step["with"]["python-version"])
        for step in _steps(job)
        if str(step.get("uses", "")).startswith("actions/setup-python@")
        and "python-version" in step.get("with", {})
    }


def test_ci_workflow_exists():
    assert CI_WORKFLOW.exists(), ".github/workflows/ci.yml not found"


def test_ci_runs_dependency_audit_on_runtime_requirements():
    """Issue #42: a real run step audits the runtime requirements."""
    audits = [c for c in _all_run_commands() if "pip-audit" in c]
    assert audits, "CI must run pip-audit in a run step"
    assert any("-r requirements.txt" in c for c in audits), (
        "pip-audit must audit the runtime requirements.txt"
    )


def test_ci_dependency_audit_is_not_a_required_check():
    """Advisory-database drift must not freeze every merge: the audit lives in
    its own job, outside the required status checks."""
    for key, job in _ci_yaml()["jobs"].items():
        if any("pip-audit" in c for c in _run_commands(job)):
            assert job.get("name", key) not in REQUIRED_CHECK_NAMES, (
                f"job {key!r} runs pip-audit but is a required status check"
            )


def test_ci_declares_read_only_permissions():
    """Issue #43: top-level permissions are read-only."""
    perms = _ci_yaml().get("permissions")
    assert perms is not None, "workflow must declare a top-level permissions block"
    assert perms.get("contents") == "read", "permissions.contents must be 'read'"
    for scope, level in perms.items():
        assert level in ("read", "none"), f"permission {scope!r} is not read-only: {level!r}"


def test_ci_jobs_do_not_widen_permissions():
    """A job-level permissions block overrides the top-level one and could
    re-grant write access to the GITHUB_TOKEN."""
    for key, job in _ci_yaml()["jobs"].items():
        perms = job.get("permissions")
        if perms is None:
            continue
        assert isinstance(perms, dict), f"job {key!r}: permissions must be a mapping"
        for scope, level in perms.items():
            assert level in ("read", "none"), (
                f"job {key!r} grants {scope}: {level}"
            )


def test_ci_actions_are_pinned_to_commit_shas():
    """Issue #43: third-party actions are pinned to a full 40-char commit SHA,
    not a floating tag like @v7; Dependabot keeps the pins current."""
    uses = re.findall(r"uses:\s*([^\s]+)", _ci_text())
    third_party = [u for u in uses if "/" in u and not u.startswith("./")]
    assert third_party, "expected at least one third-party action"
    for ref in third_party:
        assert SHA_REF.match(ref), f"action not pinned to a 40-char commit SHA: {ref}"


def test_ci_every_checkout_step_disables_persist_credentials():
    """Issue #43: each checkout step, not just the file as a whole, must set
    persist-credentials: false."""
    checkouts = [
        (key, step)
        for key, job in _ci_yaml()["jobs"].items()
        for step in _steps(job)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts, "expected at least one checkout step"
    for key, step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False, (
            f"job {key!r}: checkout must set persist-credentials: false"
        )


def test_ci_runs_the_suites_on_a_second_current_python_version():
    """Issue #43: a job that actually runs pytest uses a Python version besides
    3.11, and it is a current one (3.12 or newer)."""
    versions: set[str] = set()
    for job in _ci_yaml()["jobs"].values():
        if any("pytest" in c for c in _run_commands(job)):
            versions |= _job_python_versions(job)
    assert "3.11" in versions, "3.11 must stay covered"
    current = {v for v in versions if tuple(int(p) for p in v.split(".")) >= (3, 12)}
    assert current, f"pytest must also run on Python 3.12 or newer, found: {sorted(versions)}"


def test_ci_runs_plugin_validate_in_a_run_step():
    """Issue #43: `claude plugin validate` runs in a real step. It stays
    non-strict on purpose (#49): --strict fails on the inherent bin/ warning,
    which is accepted and documented in CONTRIBUTING.md."""
    assert any("claude plugin validate" in c for c in _all_run_commands()), (
        "CI must run claude plugin validate in a run step"
    )


def test_ci_required_job_names_are_preserved():
    """The branch protection on main names these three jobs; renaming one would
    leave the required check waiting forever."""
    job_names = {job.get("name", key) for key, job in _ci_yaml()["jobs"].items()}
    for required in REQUIRED_CHECK_NAMES:
        assert required in job_names, f"required status check job name missing: {required!r}"


def test_ci_second_python_job_name_is_stable():
    """The Python 3.13 job keeps its display name so it can be made required
    later without a rename."""
    job_names = {job.get("name", key) for key, job in _ci_yaml()["jobs"].items()}
    assert "Tests (Ubuntu, Python 3.13)" in job_names
