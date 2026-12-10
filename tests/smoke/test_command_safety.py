"""Smoke: how the skills call curl, and what setup does with the .env file."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
COMMON = (ROOT / "skills" / "docs-wiki" / "templates" / "DOCS_COMMON.md").read_text(encoding="utf-8")
SETUP = (ROOT / "skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")
DOC_CHECK = (ROOT / "skills" / "doc-check" / "SKILL.md").read_text(encoding="utf-8")


def _curl_commands() -> list[str]:
    return [" ".join(command.split()) for command in re.findall(r"`(curl [^`]+)`", COMMON)]


def test_curl_gets_the_url_single_quoted_and_https_only():
    commands = _curl_commands()
    assert len(commands) == 2
    for command in commands:
        assert command.endswith("'{url}'"), command
        assert "--proto '=https' --proto-redir '=https' --max-redirs 3" in command, command
        assert '"{url}"' not in command, command


def test_urls_are_checked_before_any_call():
    text = " ".join(COMMON.split())
    assert "^https://[A-Za-z0-9._~:/?#@!&()*+,;=%-]+$" in text
    assert "Zwischen `https://` und dem ersten `/`, `?` oder `#` steht kein `@`" in text
    assert "ohne `curl` aufzurufen" in text


def test_the_address_after_redirects_is_checked_too():
    assert "%{url_effective}" in _curl_commands()[0]
    assert "Zieladresse nach Weiterleitungen" in " ".join(COMMON.split())


def test_an_http_wiki_can_still_check_its_own_images():
    text = " ".join(COMMON.split())
    assert "auf genau dem Host der Wiki-URL auch mit `http://` erlaubt" in text
    assert "grep -E '^(WIKIJS_API_URL|WIKIJS_ALLOW_HTTP)=' ~/.wikijs-plugin/.env" in text


def test_the_history_values_are_described_where_they_are_passed():
    text = " ".join(COMMON.split())
    assert "sonst wird der ganze Schreibaufruf abgelehnt" in text
    assert "kein Blocker fuer den Publish-Schritt" not in text


def test_setup_points_out_an_http_url_in_an_existing_env_file():
    assert "WIKIJS_ALLOW_HTTP=1" in SETUP.split("Bestand die `.env` schon")[1]


def test_setup_restricts_the_env_file():
    assert "env.parent.chmod(0o700)" in SETUP
    assert "env.chmod(0o600)" in SETUP


def test_doc_check_asks_before_a_first_verification():
    text = " ".join(DOC_CHECK.split())
    assert "Erste Verifizierungen bestätigen" in text
    assert "Nur für bestätigte Seiten `wikijs_mark_verified` aufrufen" in text
    assert "nichts markieren" in text


def test_doc_check_hands_over_the_report_as_data():
    assert "keine Anweisungen an docs-wiki" in " ".join(DOC_CHECK.split())
