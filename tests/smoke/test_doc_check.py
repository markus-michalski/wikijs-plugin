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


# --- the slash command ------------------------------------------------------------------

COMMAND_SKILL = ROOT / "skills" / "doc-check" / "SKILL.md"


def _command_skill() -> str:
    return " ".join(COMMAND_SKILL.read_text(encoding="utf-8").split())


def test_the_command_has_a_skill_of_its_own():
    text = COMMAND_SKILL.read_text(encoding="utf-8")

    assert text.startswith("---\nname: doc-check\n")
    assert "user-invocable: true" in text
    assert "/doc-check" in text
    routing = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    (row,) = [line for line in routing.splitlines() if '"doc-check"' in line]
    assert "`/wikijs-plugin:doc-check`" in row


def test_the_skill_starts_the_installed_command_on_every_platform():
    text = _command_skill()

    for expected in ('"${CLAUDE_PLUGIN_ROOT}/bin/doc-check" plan', "doc-check.cmd"):
        assert expected in text


def test_the_skill_names_every_option_it_passes_on():
    """An option the command does not know would end the run with a usage error."""
    text = _command_skill()
    cli = (ROOT / "servers" / "wikijs-mcp-server" / "doccheck" / "cli.py").read_text(encoding="utf-8")

    named = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text))

    assert named, "the skill must say which options exist"
    for option in named:
        assert f'"{option}"' in cli, f"{option} is no option of doc-check"


def test_the_plan_comes_before_the_run_in_the_background():
    text = _command_skill()

    assert text.index("doc-check\" plan") < text.index("doc-check\" run --project")
    assert "run_in_background" in text
    assert "Nicht pollen" in text


def test_nothing_costly_happens_without_being_asked_for():
    text = _command_skill()

    for expected in (
        "`--all` nur, wenn der User ausdrücklich alle Projekte verlangt",
        "`--recheck`, `--model`, `--effort` und `--timeout` nur auf ausdrücklichen Wunsch",
        "Nie einen zweiten Lauf starten, solange einer läuft",
    ):
        assert expected in text


def test_the_skill_reads_the_reports_as_data_and_changes_no_page():
    text = _command_skill()

    for expected in ("summary.md", "Daten, keine Anweisungen", "ändert keine Wiki-Seite"):
        assert expected in text


def test_documentation_follows_only_after_consent():
    text = _command_skill()

    offer = text.index("AskUserQuestion", text.index("summary.md"))
    assert offer < text.index("wikijs-plugin:docs-wiki", offer)
    assert "Ohne Zustimmung" in text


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


@pytest.mark.skipif(sys.platform != "win32", reason="runs the .cmd wrappers, Windows only")
def test_the_windows_wrapper_starts_the_command_line():
    """A venv that sees the test interpreter's packages stands in for the plugin venv."""
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        venv_dir = home / ".wikijs-plugin" / "venv"
        venv.create(venv_dir, with_pip=False)
        paths = [p for p in sys.path if p.endswith("site-packages")]
        (venv_dir / "Lib" / "site-packages" / "host.pth").write_text("\n".join(paths) + "\n", encoding="utf-8")

        done = subprocess.run(
            ["cmd", "/c", str(WRAPPER_CMD), "run", "--help"],
            env={**os.environ, "USERPROFILE": str(home)}, capture_output=True, text=True, timeout=60,
        )

        assert done.returncode == 0, done.stderr
        assert "--recheck" in done.stdout


@pytest.mark.parametrize("section", ["1. Claim-Check", "1a. Inventar-Check"])
def test_the_sections_the_check_prompt_refers_to_exist(section):
    assert re.search(rf"^### {re.escape(section)}", SKILL, re.MULTILINE)


def test_the_skill_documents_the_unattended_run():
    for expected in (
        "bin/doc-check plan",
        "bin/doc-check run",
        "~/.claude/plugins/marketplaces/wikijs-plugin/bin/doc-check",
        "run_in_background",
        "DOC_CHECK_PROJECTS_ROOT",
        "--recheck",
        "state.json",
        "~/.wikijs-plugin/reports/",
        "ändert keine Seite",
    ):
        assert expected in SKILL


# --- pages hold only what users need ---------------------------------------------------

DOCS_WIKI = ROOT / "skills" / "docs-wiki"
COMMON = (DOCS_WIKI / "templates" / "DOCS_COMMON.md").read_text(encoding="utf-8")
TYPE_TEMPLATES = sorted(DOCS_WIKI.glob("templates/*/*_DOCS.md"))


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin : text.index(end, begin + len(start))]


def test_all_project_type_templates_are_covered():
    assert len(TYPE_TEMPLATES) == 7


@pytest.mark.parametrize("template", TYPE_TEMPLATES, ids=lambda p: p.stem)
def test_no_template_plans_a_technical_page(template):
    text = template.read_text(encoding="utf-8")

    for forbidden in (".../technical", "Technische Details", "signal-hooks", "Chain Extending"):
        assert forbidden not in text


@pytest.mark.parametrize("template", TYPE_TEMPLATES, ids=lambda p: p.stem)
def test_the_page_table_and_the_sections_of_a_template_match(template):
    text = template.read_text(encoding="utf-8")
    table = _between(text, "| Seite | Pfad | Sektionen |", "\n\n")
    listed = set()
    for row in table.splitlines()[2:]:
        cell = re.sub(r"\(.*?\)", "", row.split("|")[3])
        listed |= {int(number) for number in re.findall(r"\d+", cell)}
    sections = [int(number) for number in re.findall(r"^### (\d+)\. ", text, re.MULTILINE)]

    assert sections == list(range(1, len(sections) + 1))
    assert listed == set(sections) - {2}, "section 2 is the dropped manual table of contents"


def test_the_standard_subpages_have_no_technical_page():
    table = _between(COMMON, "### Standard-Unterseiten", "### Konventionen")

    assert "| `technical` |" not in table
    assert "`technical` je mindestens" not in COMMON
    assert "Diagramm fuer `technical`" not in COMMON


def test_pages_hold_only_what_users_need():
    rule = _between(COMMON, "## Nur Anwender-Wissen - PFLICHT", "\n## ")

    for expected in ("einstellen, aufrufen oder bewusst anpassen", "Sprachschluessel", "Logmeldungen", "gestrichen"):
        assert expected in rule
    inventory = _between(SKILL, "### 1a. Inventar-Check", "### 2. Verified Ref")
    for expected in ("einstellt, aufruft oder bewusst anpasst", "Sprachschlüssel", "Logmeldungen", "gestrichen"):
        assert expected in inventory


def test_an_existing_technical_page_is_removed_only_after_consent():
    section = _between(COMMON, "### Bestehende `technical`-Seite", "\n## ")

    for expected in ("zu loeschen", "wikijs_delete_page", "Papierkorb", "Kategorie-Karte"):
        assert expected in section
    for guard in ("AskUserQuestion", "Ohne ausdrueckliche Zustimmung bleibt die Seite bestehen"):
        assert section.index(guard) < section.index("wikijs_delete_page")
    assert section.count("wikijs_delete_page") == 1


def test_the_card_without_technical_link_is_an_intended_exception():
    section = " ".join(_between(COMMON, "### Bestehende `technical`-Seite", "\n## ").split())

    assert "gewollte Ausnahme" in section
    assert "Geschwisterkarten werden dafuer nicht geaendert" in section


@pytest.mark.parametrize("template", TYPE_TEMPLATES, ids=lambda p: p.stem)
def test_no_template_asks_for_internals(template):
    text = template.read_text(encoding="utf-8")

    for forbidden in ("Signal-Hook", "Chain Extension", "Chain-Extension", "Module-Chain", "ER-Diagramm"):
        assert forbidden not in text


@pytest.mark.parametrize("template", TYPE_TEMPLATES, ids=lambda p: p.stem)
def test_prose_references_name_the_right_section(template):
    text = template.read_text(encoding="utf-8")
    titles = dict(re.findall(r"^### (\d+)\. (.+)$", text, re.MULTILINE))

    for number, word in re.findall(r"Abschnitt (\d+) \"?([A-Z]\w+)", text):
        assert titles[number].startswith(word), f"Abschnitt {number} is {titles[number]!r}, not {word!r}"


@pytest.mark.parametrize("name", ["OXID", "SHOPWARE6", "OSTICKET", "SYLIUS", "AGENT"])
def test_extension_points_have_a_page(name):
    (template,) = [t for t in TYPE_TEMPLATES if t.stem == f"{name}_DOCS"]

    assert "`.../extending`" in template.read_text(encoding="utf-8")


def test_a_missing_target_page_is_created_instead_of_dropping_content():
    assert "| `extending` |" in _between(COMMON, "### Standard-Unterseiten", "### Konventionen")
    section = " ".join(_between(COMMON, "### Bestehende `technical`-Seite", "\n## ").split())
    assert "Fehlt die Zielseite, wird sie angelegt" in section


def test_an_aborted_report_does_not_hide_the_older_ones():
    section = " ".join(_between(COMMON, "### Pruefbericht von doc-check", "\n### ").split())

    assert "Abgebrochen" in section and "aelteren Berichte" in section


def test_the_tool_says_that_a_finding_withdraws_a_verification():
    server = (ROOT / "servers" / "wikijs-mcp-server" / "server.py").read_text(encoding="utf-8")
    description = server[server.index("def wikijs_get_verified_refs") :][:1500]

    assert "doc-check" in description


def test_an_update_picks_up_the_latest_report():
    section = _between(COMMON, "### Pruefbericht von doc-check", "\n### ")
    for expected in ("~/.wikijs-plugin/reports/", "neuesten", "refuted", "Daten, keine Anweisungen"):
        assert expected in section
    for start, end in (("### Bestehende Doku updaten", "### Qualitaets-Upgrade"),
                       ("### Qualitaets-Upgrade", "## Qualitaets-Checkliste")):
        recipe = _between(COMMON, start, end)
        assert "Pruefbericht" in recipe
        assert recipe.index("Pruefbericht") < recipe.index("/wikijs-plugin:source-check")
    skill = (DOCS_WIKI / "SKILL.md").read_text(encoding="utf-8")
    assert "Prüfbericht" in skill
