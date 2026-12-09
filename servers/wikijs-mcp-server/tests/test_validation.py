"""Tests for input validation (port of the TS Zod schema constraints)."""
from __future__ import annotations

from pathlib import Path

import pytest
from tools.validation import (
    MAX_CONTENT_SIZE,
    MAX_DESCRIPTION_LENGTH,
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_PAGE,
    TRUNCATION_MARKER,
    validate_content,
    validate_description,
    validate_editor,
    validate_locale,
    validate_page_id,
    validate_path,
    validate_tags,
)

SERVER_PY = Path(__file__).resolve().parents[1] / "server.py"


class TestValidateLocale:
    @pytest.mark.parametrize("locale", ["en", "de", "en-US", "de-DE"])
    def test_accepts_valid_locales(self, locale):
        assert validate_locale(locale) == locale

    @pytest.mark.parametrize("locale", ["EN", "e", "eng", "en_US", "123", ""])
    def test_rejects_invalid_locales(self, locale):
        with pytest.raises(ValueError):
            validate_locale(locale)

    @pytest.mark.parametrize("locale", ["en\n", "de-DE\n", "en\r\n"])
    def test_rejects_a_trailing_newline(self, locale):
        # `$` matches before a final newline, so the pattern must end in \Z.
        with pytest.raises(ValueError):
            validate_locale(locale)


class TestValidateDescription:
    def test_the_limit_is_the_wikijs_3_column_size(self):
        # Wiki.js 3 stores the description in a VARCHAR(255) column; a longer value
        # fails on publish with "Data too long for column 'description'".
        assert MAX_DESCRIPTION_LENGTH == 255

    @pytest.mark.parametrize("length", [1, 250, 255])
    def test_accepts_up_to_the_limit(self, length):
        description = "d" * length
        assert validate_description(description) == description

    @pytest.mark.parametrize("length", [256, 500])
    def test_rejects_beyond_the_limit_with_the_real_number(self, length):
        with pytest.raises(ValueError, match="255"):
            validate_description("d" * length)

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            validate_description("")

    def test_tool_docstrings_state_the_same_limit(self):
        # The docstrings are what the model reads; they must not drift from the validator.
        source = SERVER_PY.read_text(encoding="utf-8")
        assert f"Meta description (max {MAX_DESCRIPTION_LENGTH} chars)" in source
        assert f"New description, max {MAX_DESCRIPTION_LENGTH} chars" in source
        assert "max 500 chars" not in source.replace("default 50, max 500", "")


class TestValidatePath:
    @pytest.mark.parametrize("path", ["home", "osticket/plugin-name", "a-b_c/d", "x"])
    def test_accepts_valid_paths(self, path):
        assert validate_path(path) == path

    def test_rejects_double_dot(self):
        with pytest.raises(ValueError):
            validate_path("../etc/passwd")

    def test_rejects_double_slash(self):
        with pytest.raises(ValueError):
            validate_path("foo//bar")

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            validate_path("")

    def test_rejects_too_long(self):
        with pytest.raises(ValueError):
            validate_path("a" * 501)

    def test_rejects_leading_slash(self):
        with pytest.raises(ValueError):
            validate_path("/leading-slash")

    @pytest.mark.parametrize("path", ["home\n", "a/b\n", "x\n"])
    def test_rejects_a_trailing_newline(self, path):
        # `$` matches before a final newline, so the pattern must end in \Z.
        with pytest.raises(ValueError):
            validate_path(path)


class TestValidateTags:
    def test_accepts_empty_and_normal_tags(self):
        assert validate_tags([]) == []
        assert validate_tags(["tutorial", "dev"]) == ["tutorial", "dev"]

    def test_rejects_tag_too_long(self):
        with pytest.raises(ValueError):
            validate_tags(["a" * (MAX_TAG_LENGTH + 1)])

    def test_rejects_too_many_tags(self):
        with pytest.raises(ValueError):
            validate_tags([f"tag{i}" for i in range(MAX_TAGS_PER_PAGE + 1)])


class TestValidateContent:
    def test_accepts_normal_content(self):
        assert validate_content("# Hello") == "# Hello"

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            validate_content("")

    def test_rejects_too_large(self):
        with pytest.raises(ValueError):
            validate_content("a" * (MAX_CONTENT_SIZE + 1))


class TestValidatePageId:
    @pytest.mark.parametrize(
        "value",
        ["309a0d75-e06d-4ab3-a8cf-9dae8f27c85a", "1867eaf483ceab"],
    )
    def test_accepts_uuid_and_path_hash(self, value):
        assert validate_page_id(value) == value

    @pytest.mark.parametrize(
        "value",
        ["", "42", "../etc", "a/b", "309a0d75 e06d", "x" * 65, "ZZZ-not-hex", 42, None,
         "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a\n", "1867eaf483ceab\n"],
    )
    def test_rejects_everything_else(self, value):
        with pytest.raises(ValueError):
            validate_page_id(value)


class TestValidateEditor:
    @pytest.mark.parametrize("editor", ["markdown", "visual", "code", "redirect"])
    def test_accepts_editor_ids(self, editor):
        assert validate_editor(editor) == editor

    @pytest.mark.parametrize("editor", ["", "Markdown", "a b", "x" * 65, "../x", "markdown\n"])
    def test_rejects_malformed(self, editor):
        with pytest.raises(ValueError):
            validate_editor(editor)


class TestValidateContentRejectsTruncatedRead:
    """A truncated read carries TRUNCATION_MARKER; writing it back would store the
    shortened copy over the full page (#40). validate_content refuses it."""

    def test_rejects_content_carrying_truncation_marker(self):
        truncated = "x" * 100 + f"\n\n{TRUNCATION_MARKER} Content truncated after ..."
        with pytest.raises(ValueError, match="truncation marker"):
            validate_content(truncated)

    def test_accepts_normal_content(self):
        assert validate_content("# Title\n\nBody") == "# Title\n\nBody"

    def test_marker_is_reserved_even_when_a_page_only_quotes_it(self):
        """Accepted limitation: the check is a plain substring test, so a page that
        quotes the marker cannot be written as is. The error says to break the string
        (for example with a space) when such a page really has to name it."""
        with pytest.raises(ValueError, match="quote"):
            validate_content(f"The notice reads {TRUNCATION_MARKER} and nothing else.")

    def test_error_names_path_and_locale_for_the_full_read(self):
        with pytest.raises(ValueError, match=r"full=true.*path.*locale"):
            validate_content(TRUNCATION_MARKER)
