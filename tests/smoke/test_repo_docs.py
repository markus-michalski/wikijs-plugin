"""Smoke: the repository docs (README, SECURITY.md, CONTRIBUTING.md) stay
consistent with the facts they describe. These guard the concrete errors the
v2.4.0 audit found (#48): stale version/scan claims, a wrong delete wording,
missing skills and modules in the architecture tree.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
SECURITY = (ROOT / ".github" / "SECURITY.md").read_text(encoding="utf-8")
CONTRIBUTING = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
DEPENDABOT = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
PLUGIN_JSON = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))


def test_security_supported_versions_matches_current_major():
    """SECURITY.md must not still claim a pre-1.0 (`0.x`) state once the plugin
    has shipped a higher major."""
    major = PLUGIN_JSON["version"].split(".")[0]
    assert major != "0"
    assert "0.x" not in SECURITY, "SECURITY.md still claims a pre-1.0 (0.x) release line"
    assert "has not yet reached" not in SECURITY
    assert f"{major}.x" in SECURITY, f"SECURITY.md should name the current {major}.x release line"


def test_security_dependabot_frequency_matches_config():
    """The Dependabot scan cadence SECURITY.md states must equal the interval in
    dependabot.yml (currently monthly, previously documented as weekly)."""
    intervals = set(re.findall(r'interval:\s*"(\w+)"', DEPENDABOT))
    assert intervals, "no interval found in dependabot.yml"
    stated = re.search(r"Dependabot scans (\w+)", SECURITY)
    assert stated, "SECURITY.md does not state how often Dependabot scans"
    assert stated.group(1) in intervals, (
        f"SECURITY.md says Dependabot scans {stated.group(1)}, "
        f"dependabot.yml uses {sorted(intervals)}"
    )


def test_readme_delete_tool_is_not_described_as_permanent():
    """wikijs_delete_page moves a page to the recycle bin; it does not delete
    permanently."""
    assert "Permanently delete" not in README
    assert "recycle bin" in README


def test_readme_documents_doc_check():
    """The doc-check skill and its unattended runner must be documented."""
    assert "/wikijs-plugin:doc-check" in README
    assert "bin/doc-check" in README


def test_readme_has_the_install_command_line():
    """The README names the command that installs the plugin from its marketplace."""
    assert "/plugin install wikijs-plugin --marketplace markus-michalski/wikijs-plugin" in README


def test_contributing_architecture_tree_is_current():
    """The architecture tree must list the modules and skills the audit found
    missing (#48)."""
    for needed in ("doccheck/", "db.py", "history.py", "source-check", "translation-check", "doc-check"):
        assert needed in CONTRIBUTING, f"CONTRIBUTING.md architecture tree is missing {needed}"
