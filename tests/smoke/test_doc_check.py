"""Smoke: wiring of the unattended source check."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
WRAPPER = ROOT / "bin" / "doc-check"
WRAPPER_CMD = ROOT / "bin" / "doc-check.cmd"
SKILL = (ROOT / "skills" / "source-check" / "SKILL.md").read_text(encoding="utf-8")


def test_wrappers_go_through_the_venv_launcher():
    assert os.access(WRAPPER, os.X_OK) or sys.platform == "win32"
    for wrapper, launcher in ((WRAPPER, "run-server"), (WRAPPER_CMD, "run-server.cmd")):
        content = wrapper.read_text(encoding="utf-8")
        assert launcher in content
        assert "doc_check.py" in content
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "bin/doc-check text eol=lf" in attributes
    assert "bin/doc-check.cmd text eol=crlf" in attributes


@pytest.mark.skipif(sys.platform == "win32", reason="the venv has no packages installed for the import on Windows")
def test_the_posix_wrapper_starts_the_command_line():
    """A venv that sees the test interpreter's packages stands in for the plugin venv."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        venv_dir = home / ".wikijs-plugin" / "venv"
        venv.create(venv_dir, with_pip=False)
        site = next((venv_dir / "lib").glob("python*/site-packages"))
        paths = [p for p in sys.path if p.endswith("site-packages")]
        (site / "host.pth").write_text("\n".join(paths) + "\n", encoding="utf-8")

        done = subprocess.run(
            [str(WRAPPER), "--help"], env={**os.environ, "HOME": str(home)}, capture_output=True, text=True, timeout=60
        )

        assert done.returncode == 0, done.stderr
        assert "plan" in done.stdout and "run" in done.stdout


@pytest.mark.parametrize("section", ["1. Claim-Check", "1a. Inventar-Check"])
def test_the_sections_the_check_prompt_refers_to_exist(section):
    assert re.search(rf"^### {re.escape(section)}", SKILL, re.MULTILINE)


def test_the_skill_documents_the_unattended_run():
    for expected in ("bin/doc-check plan", "bin/doc-check run", "~/.wikijs-plugin/reports/", "ändert keine Seite"):
        assert expected in SKILL
