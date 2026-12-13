"""Input validation for the Wiki.js MCP tools: limits and patterns for ids, paths, locales, text and tags."""
from __future__ import annotations

import re

# Maximum response size in characters to prevent overwhelming LLM context
CHARACTER_LIMIT = 100_000

# Sentinel the client appends when it cuts a read over CHARACTER_LIMIT. It is
# detected again on every write (validate_content) so a truncated read is never
# stored back over the full page, and in a read response via the `truncated`
# flag. Named with the plugin and no spaces so it is extremely unlikely to occur
# verbatim in genuine page content.
TRUNCATION_MARKER = "[wikijs-plugin:content-truncated]"

# Maximum content size in characters for write operations
MAX_CONTENT_SIZE = 500_000

# Default pagination settings
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200

# Wiki.js 3 stores a page description in a VARCHAR(255) column. A longer value is
# accepted by the API client but rejected by the database on publish, so the limit is
# checked here with a clear message instead.
MAX_DESCRIPTION_LENGTH = 255

# Tag limits
MAX_TAG_LENGTH = 100
MAX_TAGS_PER_PAGE = 50

# update_page has no diff/merge — `content` replaces the whole page. Below
# this old-content length the guard is skipped (small pages, low blast radius).
CONTENT_SHRINK_GUARD_MIN_OLD_LEN = 200
# New content shorter than this fraction of the old content's length is
# treated as a likely accidental overwrite and blocked without confirmation.
CONTENT_SHRINK_GUARD_RATIO = 0.5

# A page over CHARACTER_LIMIT is only ever read cut off at its end. A rewrite
# that is shorter than the page and no longer contains its last N characters
# looks like such a cut copy whose notice was dropped, and needs confirmation.
CONTENT_TAIL_GUARD_CHARS = 200

# `\Z`, not `$`: `$` also matches before a final newline, which would let "en\n" through.
_LOCALE_RE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?\Z")
_PAGE_ID_RE = re.compile(
    r"^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-f]{8,32})\Z"
)
_VERSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}\Z")
_EDITOR_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}\Z")
_PATH_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9\-_/]*[a-zA-Z0-9]\Z|^[a-zA-Z0-9]\Z")
# Repo names and git refs end up in command lines, so only plain characters, and never a
# leading "-", which a command would read as an option.
_SOURCE_REPO_RE = re.compile(r"^(?!\.{1,2}\Z)[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}\Z")
_SOURCE_REF_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./+-]{0,199}\Z")


def validate_locale(locale: str) -> str:
    """Validate a locale code (e.g. "en", "de-DE"; the wiki's German locale is "de-DE")."""
    if not _LOCALE_RE.match(locale):
        raise ValueError('Locale must be a valid language code (e.g., "en", "de-DE")')
    return locale


def validate_path(path: str) -> str:
    """Validate a page path without leading slash."""
    if not (1 <= len(path) <= 500):
        raise ValueError("Path must be between 1 and 500 characters")
    if not _PATH_RE.match(path):
        raise ValueError(
            "Path must contain only alphanumeric characters, hyphens, underscores, and forward slashes"
        )
    if ".." in path or "//" in path:
        raise ValueError('Path must not contain ".." or "//"')
    return path


def validate_tags(tags: list[str]) -> list[str]:
    """Validate a list of page tags."""
    if len(tags) > MAX_TAGS_PER_PAGE:
        raise ValueError(f"Maximum {MAX_TAGS_PER_PAGE} tags per page")
    for tag in tags:
        if not (1 <= len(tag) <= MAX_TAG_LENGTH):
            raise ValueError(f"Tag must not exceed {MAX_TAG_LENGTH} characters")
    return tags


def validate_content(content: str) -> str:
    """Validate page content (Markdown or HTML).

    Also refuses content that still carries the TRUNCATION_MARKER: that text is a
    truncated read of a large page, and writing it back would overwrite the rest
    of the page with the shortened copy (the data loss this guards against).
    The test is a plain substring match, so the marker is reserved: a page that
    only quotes it must break the string up. That limitation is deliberate, a
    narrower match could be defeated by a slightly edited notice.
    """
    if not (1 <= len(content) <= MAX_CONTENT_SIZE):
        raise ValueError(f"Content must not exceed {MAX_CONTENT_SIZE} characters")
    if TRUNCATION_MARKER in content:
        raise ValueError(
            "Refusing to write content that still carries the truncation marker "
            f"{TRUNCATION_MARKER}. This is a truncated read of a large page; writing "
            "it back would overwrite the rest of the page with the shortened copy. "
            "Re-read the whole page with wikijs_get_page(full=true, path=..., locale=...) "
            "(the same path AND locale as the page you are writing) and send the complete "
            "content. If a page really has to quote the marker text, break it up when "
            "writing it (for example with a space), the marker is reserved."
        )
    return content


def validate_page_id(page_id: str) -> str:
    """Validate a Wiki.js 3 page ID: a UUID, or the hex path hash it also accepts."""
    if not isinstance(page_id, str) or not _PAGE_ID_RE.match(page_id):
        raise ValueError("Page ID must be a UUID (e.g. 309a0d75-e06d-4ab3-a8cf-9dae8f27c85a)")
    return page_id


def validate_version_id(version_id: str) -> str:
    """Validate a page version ID (a UUID as Wiki.js hands it out)."""
    if not isinstance(version_id, str) or not _VERSION_ID_RE.match(version_id):
        raise ValueError("Version ID must be the ID of a page version (letters, digits and hyphens)")
    return version_id


MAX_LOCALE_RELATIONS = 10


def validate_locale_relations(relations: list[dict[str, str]]) -> list[dict[str, str]]:
    """Validate a page's translation set: [{"locale": "en", "path": "mcp/x"}, ...].

    The list states the WHOLE set of counterparts in other locales, so an empty
    list is valid (it unlinks the page).
    """
    if not isinstance(relations, list) or len(relations) > MAX_LOCALE_RELATIONS:
        raise ValueError(f"localeRelations must be a list of at most {MAX_LOCALE_RELATIONS} entries")
    checked: list[dict[str, str]] = []
    for entry in relations:
        if not isinstance(entry, dict) or set(entry) != {"locale", "path"}:
            raise ValueError('Each localeRelations entry must be {"locale": ..., "path": ...}')
        checked.append({"locale": validate_locale(entry["locale"]), "path": validate_path(entry["path"])})
    return checked


def validate_editor(editor: str) -> str:
    """Validate an editor id (e.g. "markdown"). Which ones exist is up to the wiki."""
    if not isinstance(editor, str) or not _EDITOR_RE.match(editor):
        raise ValueError('Editor must be a lowercase id such as "markdown"')
    return editor


def validate_title(title: str) -> str:
    """Validate a page title (max 200 chars)."""
    if not (1 <= len(title) <= 200):
        raise ValueError("Title must be between 1 and 200 characters")
    return title


def validate_description(description: str) -> str:
    """Validate a page description / meta description (max MAX_DESCRIPTION_LENGTH chars)."""
    if not (1 <= len(description) <= MAX_DESCRIPTION_LENGTH):
        raise ValueError(
            f"Description must be between 1 and {MAX_DESCRIPTION_LENGTH} characters "
            "(the Wiki.js description column holds 255)"
        )
    return description


def validate_source_repo(value: str) -> str:
    """A source repository name, stripped. Empty means "not given"."""
    value = value.strip()
    if value and not _SOURCE_REPO_RE.match(value):
        raise ValueError(
            'sourceRepo must be a repository name: letters, digits, "_", "." and "-", not starting with "-"'
        )
    return value


def validate_source_ref(value: str) -> str:
    """A commit, tag or branch name, stripped. Empty means "not given"."""
    value = value.strip()
    if value and not _SOURCE_REF_RE.match(value):
        raise ValueError(
            'sourceRef must be a commit, tag or branch name: letters, digits, "_", ".", "/", "+" and "-", '
            'not starting with "-"'
        )
    return value


def is_source_repo(value: str) -> bool:
    return bool(_SOURCE_REPO_RE.match(value))


def is_source_ref(value: str) -> bool:
    return bool(_SOURCE_REF_RE.match(value))
