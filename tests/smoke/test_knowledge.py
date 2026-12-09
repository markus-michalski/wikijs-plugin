"""Smoke: the shipped knowledge assets exist and are structurally intact.

wikijs-plugin ships no project-type/task-type knowledge base like
mm-dev-toolkit, but it is not knowledge-free (the old version of this test only
asserted a missing directory). The docs-wiki skill ships Markdown templates that
drive every generated wiki page, and translation-check ships a glossary that is
the deterministic lower bound of the naturalness check. These are the plugin's
shipped knowledge; this file validates they are present and parse, so an
accidental deletion, an emptied template or a renamed glossary is caught early.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = ROOT / "skills" / "docs-wiki" / "templates"
GLOSSARY = ROOT / "skills" / "translation-check" / "reference" / "glossary.md"

TYPE_TEMPLATES = sorted(TEMPLATES_DIR.glob("*/*_DOCS.md"))


def test_shared_template_files_are_shipped():
    """The two type-agnostic templates every page generation relies on."""
    for name in ("DOCS_COMMON.md", "SCREENSHOTS.md"):
        path = TEMPLATES_DIR / name
        assert path.is_file(), f"missing shared template: {path}"
        assert path.read_text(encoding="utf-8").lstrip().startswith("#"), (
            f"{path} does not start with a Markdown heading"
        )


def test_per_type_doc_templates_are_shipped_and_have_a_heading():
    """docs-wiki ships one <TYPE>_DOCS.md per supported project type; each must be
    non-empty and start with an H1."""
    assert TYPE_TEMPLATES, f"no *_DOCS.md templates found under {TEMPLATES_DIR}"
    for template in TYPE_TEMPLATES:
        text = template.read_text(encoding="utf-8")
        assert text.strip(), f"{template} is empty"
        assert text.lstrip().startswith("# "), f"{template} has no H1 heading"


@pytest.mark.parametrize(
    "project_type",
    ["MCP", "Shopware6", "Sylius", "OXID", "Bash", "Agent", "osTicket"],
)
def test_the_documented_project_types_each_ship_a_template(project_type):
    """The project types docs-wiki claims to support (see its SKILL.md) must each
    have a template directory with a *_DOCS.md file."""
    matches = list((TEMPLATES_DIR / project_type).glob("*_DOCS.md"))
    assert matches, f"no *_DOCS.md template for documented project type {project_type}"


def test_translation_glossary_is_shipped_and_structured():
    """translation-check ships the naturalness glossary; validate the sections and
    the FAIL column the check keys on actually exist, and that it still points
    users to the per-user override file (not the shipped copy) for additions."""
    assert GLOSSARY.is_file(), f"missing glossary: {GLOSSARY}"
    text = GLOSSARY.read_text(encoding="utf-8")

    assert text.lstrip().startswith("# "), "glossary has no H1 heading"
    # Section structure the check relies on.
    for heading in ("IT-Fachbegriffe", "Englische Version"):
        assert heading in text, f"glossary section missing: {heading}"
    # The only column that triggers a finding (see SKILL.md / the glossary preamble).
    assert "Falsch (FAIL)" in text, "glossary lost its FAIL column"
    # User additions belong in the per-user override, not the shipped file.
    assert "glossary.local.md" in text, "glossary no longer points to the local override file"
