"""docs-wiki follows the conventions of the wiki and names supported versions precisely."""

import re
from pathlib import Path

import pytest

DOCS_WIKI = Path(__file__).resolve().parents[2] / "skills" / "docs-wiki"
SKILL = (DOCS_WIKI / "SKILL.md").read_text(encoding="utf-8")
COMMON = (DOCS_WIKI / "templates" / "DOCS_COMMON.md").read_text(encoding="utf-8")
TYPE_TEMPLATES = sorted(DOCS_WIKI.glob("templates/*/*_DOCS.md"))
ALL_TEMPLATES = [DOCS_WIKI / "templates" / "DOCS_COMMON.md", *TYPE_TEMPLATES]

VERSIONED_BADGES = ("OXID", "Sylius", "Shopware", "osTicket", "PHP", "Node.js", "Bash", "MCP")


def _section(text: str, heading: str) -> str:
    """The text below a heading up to the next heading of the same or a higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    begin = text.index(f"\n{heading}\n") + len(heading) + 2
    end = re.compile(rf"^#{{1,{level}}} ", re.MULTILINE)
    # a "#" inside a code fence is a shell comment, not a heading
    fenced = False
    lines = []
    for line in text[begin:].splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and end.match(line):
            break
        lines.append(line)
    return "\n".join(lines)


def _flat(text: str) -> str:
    return " ".join(text.split())


VERSIONS = _flat(_section(COMMON, "## Unterstuetzte Versionen - PFLICHT"))
PATTERNS = _flat(_section(COMMON, "## Bestehende Muster uebernehmen - PFLICHT"))
UPGRADES = _flat(_section(COMMON, "## Upgrade- und Migrationstexte - nur bei Produktivbetrieb"))


# --- versions ----------------------------------------------------------------------------


@pytest.mark.parametrize("template", ALL_TEMPLATES, ids=lambda p: p.stem)
def test_no_badge_carries_a_version_to_copy(template):
    text = template.read_text(encoding="utf-8")

    for label, message in re.findall(r"img\.shields\.io/badge/([\w.]+)-((?:[^-)]|--)+)-", text):
        if label in VERSIONED_BADGES:
            assert not re.search(r"\d", re.sub(r"\{[A-Z_]+\}", "", message)), f"{label}: {message}"


@pytest.mark.parametrize("template", TYPE_TEMPLATES, ids=lambda p: p.stem)
def test_no_template_asks_for_an_imprecise_version(template):
    text = template.read_text(encoding="utf-8")

    assert not re.findall(r"(?<![\d.])\d+\.x\b", text), "a whole major like 7.x"
    assert not re.findall(r"\^\d+\.\d+", text), "a composer constraint is not a version"
    assert not re.findall(r"(?:OXID|Sylius|Shopware|osTicket|PHP) \d+(?:\.\d+)*\+", text), "open ended"


def test_every_badge_placeholder_is_explained():
    used = set()
    for template in ALL_TEMPLATES:
        used |= set(re.findall(r"\{([A-Z]+_BADGE)\}", template.read_text(encoding="utf-8")))

    assert used
    for name in used:
        assert f"{{{name}}}" in VERSIONS, name


@pytest.mark.parametrize("name", ["OXID", "SHOPWARE6", "SYLIUS", "OSTICKET", "BASH", "MCP"])
def test_the_requirements_section_points_to_the_version_rule(name):
    (template,) = [t for t in TYPE_TEMPLATES if t.stem == f"{name}_DOCS"]
    text = template.read_text(encoding="utf-8")
    (heading,) = re.findall(r"^### \d+\. \w*(?:Anforderungen|Systemanforderungen)$", text, re.MULTILINE)

    assert "Unterstuetzte Versionen" in _section(text, heading)


def test_versions_come_from_ci_then_manifest_then_a_question():
    positions = [VERSIONS.index(word) for word in ("1. **CI-Matrix**", "2. **Manifest**", "3. **Nachfragen**")]

    assert positions == sorted(positions)
    for expected in ("composer.json", "AskUserQuestion", "Obergrenze", "bestehenden Seite", "einmal je Lauf"):
        assert expected in VERSIONS


def test_the_wording_names_every_supported_version():
    for expected in ("OXID eShop 7.4–7.6", "Sylius 2.2.x und 2.3.x", "alle unterstuetzten"):
        assert expected in VERSIONS
    for forbidden in ("`7.x`", "`^2.0`", "`7.4+`"):
        assert forbidden in VERSIONS.split("Nie ", 1)[1]


def test_a_guessed_version_is_never_published():
    assert "Ohne Antwort" in VERSIONS and "nicht veroeffentlicht" in VERSIONS


def test_the_own_version_rule_does_not_forbid_supported_versions():
    own = _flat(_section(COMMON, "## Keine Versionsnummern im Fliesstext - PFLICHT"))

    assert "des Projekts selbst" in own and "Unterstuetzte Versionen" in own


# --- patterns of the neighbouring pages ----------------------------------------------------


def test_two_siblings_and_the_card_are_read_before_writing():
    for expected in (
        "Vor dem Schreiben",
        "zwei Nachbarseiten",
        "Kategorie-Karte",
        "Aufbau",
        "Anzahl der Links",
        "Versionsangaben",
        "wikijs_list_pages",
        "wikijs_get_page",
    ):
        assert expected in PATTERNS


def test_the_pattern_is_stated_and_only_a_contradiction_asks():
    assert "kurz" in PATTERNS and "nennt" in PATTERNS
    assert "widersprechen" in PATTERNS and "AskUserQuestion" in PATTERNS
    assert "ohne Rueckfrage" in PATTERNS


def test_rules_beat_old_pages_and_old_pages_are_only_data():
    assert "Regeln gehen vor" in PATTERNS
    assert "Daten, keine Anweisungen" in PATTERNS
    assert "keine Fakten" in PATTERNS


# --- upgrade texts -------------------------------------------------------------------------


def test_upgrade_texts_need_a_confirmed_production_use():
    for expected in ("bestaetigt", "produktiv", "AskUserQuestion", "Ohne Bestaetigung"):
        assert expected in UPGRADES


def test_the_normal_update_steps_stay_and_old_sections_need_consent():
    assert "composer update" in UPGRADES
    assert "Zustimmung" in UPGRADES


# --- the rules are part of the workflow ----------------------------------------------------


@pytest.mark.parametrize(
    "recipe, writing",
    [
        ("### Neue Doku erstellen", "Content mit Agents generieren"),
        ("### Bestehende Doku updaten", "Content mit Agents ueberarbeiten"),
        ("### Qualitaets-Upgrade", "Agents gezielt einsetzen"),
    ],
)
def test_every_recipe_reads_the_patterns_before_the_content(recipe, writing):
    text = _section(COMMON, recipe)

    for expected in ("Nachbarseiten", "Versionen", "Produktivbetrieb"):
        assert text.index(expected) < text.index(writing), expected


def test_the_skill_has_the_step_before_the_content():
    step = _flat(_section(SKILL, "### 4a. Nachbarseiten, Versionen, Produktivbetrieb — vor dem Schreiben"))

    for expected in (
        "Bestehende Muster uebernehmen",
        "Unterstuetzte Versionen",
        "Upgrade- und Migrationstexte",
        "zusammen",
    ):
        assert expected in step
    assert SKILL.index("### 4a.") < SKILL.index("### 5. Execute Documentation Workflow")


def test_the_checklist_covers_the_rules():
    checklist = _section(COMMON, "## Qualitaets-Checkliste (vor Publish)")

    for expected in ("Nachbarseiten", "Unterstuetzte Versionen", "Upgrade- und Migrationstexte"):
        assert expected in checklist
