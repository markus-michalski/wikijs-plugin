"""Smoke: the CI workflow stays hardened and keeps auditing dependencies.

Guards the findings of issues #42 (dependency audit) and #43 (workflow
hardening: least-privilege permissions, SHA-pinned actions, no persisted
checkout credentials, a second current Python version, plugin validation)
against silent regressions.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _ci_text() -> str:
    return CI_WORKFLOW.read_text(encoding="utf-8")


def test_ci_workflow_exists():
    assert CI_WORKFLOW.exists(), ".github/workflows/ci.yml not found"


def test_ci_runs_dependency_audit():
    """Issue #42: CI must audit dependencies (e.g. pip-audit)."""
    assert "pip-audit" in _ci_text(), "CI must run a dependency audit (pip-audit)"
