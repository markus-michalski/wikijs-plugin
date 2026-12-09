"""Tests for input validation (port of the TS Zod schema constraints)."""
from __future__ import annotations

import pytest
from tools.validation import (
    MAX_CONTENT_SIZE,
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_PAGE,
    TRUNCATION_MARKER,
    validate_content,
    validate_editor,
    validate_locale,
    validate_page_id,
    validate_path,
    validate_tags,
)


class TestValidateLocale:
    @pytest.mark.parametrize("locale", ["en", "de", "en-US", "de-DE"])
    def test_accepts_valid_locales(self, locale):
        assert validate_locale(locale) == locale

    @pytest.mark.parametrize("locale", ["EN", "e", "eng", "en_US", "123", ""])
    def test_rejects_invalid_locales(self, locale):
        with pytest.raises(ValueError):
            validate_locale(locale)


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
