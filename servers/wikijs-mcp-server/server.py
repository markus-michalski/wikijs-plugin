"""Wiki.js MCP Server.

Provides Model Context Protocol (MCP) tools for interacting with the Wiki.js 3
REST API. Each tool validates its input and delegates to `tools/pages.py`; the
tool docstrings below are what the model reads, so keep them in step with the
validation in `tools/validation.py`.
"""
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from tools import pages
from tools.client import WikiJsClient, WikiJsError
from tools.config import MissingCredentialsError, load_credentials, load_site_id

mcp = MCPServer("wikijs-mcp")


def _is_anticipated(exc: Exception) -> bool:
    """Whether the handlers raised `exc` on purpose, with a message written for the caller.

    That is a plain ValueError (validation, not found, refused update), a WikiJsError
    and a MissingCredentialsError. Subclasses of ValueError are not: a JSONDecodeError,
    a UnicodeDecodeError or a pydantic ValidationError out of a library is a bug, and
    its text is not meant for the caller.
    """
    return type(exc) is ValueError or isinstance(exc, (WikiJsError, MissingCredentialsError))


def _tool(**options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a tool whose anticipated failures reach the caller with their text.

    The MCP SDK treats every exception other than ToolError as a crash and answers
    only "Error executing tool <name>". The handlers raise ValueError, WikiJsError
    and MissingCredentialsError with actionable messages ("Page not found ... the
    page exists in ...", the shrink guard, missing credentials), so those are
    passed on as ToolError (see `_is_anticipated`). Anything else stays a crash: the
    SDK logs it with its traceback and shows the caller no details.

    Tools are plain functions: an `async def` would hand back an unawaited coroutine
    here and its exceptions would never be caught.
    """

    def register(fn: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(fn):
            raise TypeError(f"{fn.__name__}: _tool wraps synchronous tools only")

        @functools.wraps(fn)
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                if _is_anticipated(exc):
                    raise ToolError(str(exc)) from exc
                raise

        mcp.tool(**options)(call)
        return call

    return register


_client: WikiJsClient | None = None

# A tool call waits for the wiki while the user waits for the answer. Three retries of a
# 30 s timeout would block it for about two minutes; one covers a short hiccup. The
# unattended doc-check keeps the client's default.
CHAT_MAX_RETRIES = 1


def _get_client() -> WikiJsClient:
    """Lazily construct the Wiki.js client on first tool call.

    Deferred (rather than at import time) so `import server` — e.g. from
    tests or tooling — doesn't require WIKIJS_API_URL/WIKIJS_API_TOKEN to be
    configured. `run.py` still validates credentials eagerly at process
    startup so misconfiguration fails fast for real usage.
    """
    global _client
    if _client is None:
        api_url, api_token = load_credentials()
        _client = WikiJsClient(
            api_url, api_token, site_id=load_site_id(), max_retries=CHAT_MAX_RETRIES
        )
    return _client


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
)
def wikijs_create_page(
    path: str,
    title: str,
    content: str,
    description: str,
    locale: str = "en",
    editor: str = "markdown",
    isPublished: bool = True,
    tags: list[str] | None = None,
    sourceRepo: str = "",
    sourceRef: str = "",
    summary: str = "",
    localeRelations: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Create a new page in Wiki.js with markdown or HTML content.

    Creates a new page at the specified path. If a page already exists at
    that path, the operation fails.

    Args:
        path: Page path without leading slash (e.g. "osticket/plugin-name")
        title: Page title (max 200 chars)
        content: Page content in markdown or HTML
        description: Meta description (max 255 chars)
        locale: Page locale, default "en" (German is "de-DE"); must be an active locale
            of the wiki, otherwise nothing is created
        editor: Editor id, "markdown" (default) or any other editor the wiki offers
        isPublished: Publish immediately, default True
        tags: Tags for categorization
        sourceRepo: Optional source repo name for page-history tracking (e.g.
            "wikijs-plugin"). Letters, digits, "_", "." and "-", not starting
            with "-"; anything else refuses the call. Logged to a local DB only,
            never written into the page content/description — see
            wikijs_get_page_history.
        sourceRef: Optional source commit/tag (e.g. `git rev-parse HEAD`).
            Same characters, plus "/" and "+". Same DB-only logging as sourceRepo.
        summary: Optional one-line summary of what changed. Logged to the local
            DB and also stored as the reason for change on the Wiki.js version.
        localeRelations: The page's translations, e.g.
            [{"locale": "en", "path": "mcp/wikijs-plugin"}]. Links this page to the
            counterpart in another locale so Wiki.js offers the language switcher;
            the link is symmetric (the other page shows this one too). The list is
            the WHOLE set of counterparts. The counterpart must exist already, and
            each locale must be an active locale of the wiki, otherwise nothing
            is created.

    Returns:
        Created page info with ID, path, and title.
    """
    return pages.create_page(
        _get_client(),
        path=path,
        title=title,
        content=content,
        description=description,
        locale=locale,
        editor=editor,
        is_published=isPublished,
        tags=tags,
        source_repo=sourceRepo,
        source_ref=sourceRef,
        summary=summary,
        locale_relations=localeRelations,
    )


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_get_page(
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    full: bool = False,
) -> dict[str, Any]:
    """Get a page from Wiki.js by ID or path. Returns content and metadata.

    Identify the page either by its ID (UUID) or by its path + locale.

    Content over 100,000 characters is cut by default: the response then has
    `truncated: true` and `originalLength`, and the content ends in a marker
    notice. Such a truncated read MUST NOT be written back with
    wikijs_update_page — it would overwrite the rest of the page, and the write
    is refused anyway. To get the whole page, call again with full=true and the
    SAME path and locale (DE and EN pages often share a path, so a missing locale
    would return the other language's page).

    Args:
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required when using path)
        full: Return the complete content, never truncated (by id or by path).
            Use it only when you really need the whole large page; the content
            can be very large.
    """
    return pages.get_page(_get_client(), page_id=id, path=path, locale=locale, full=full)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_list_pages(
    locale: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List all pages in Wiki.js with optional filtering and pagination.

    Use the offset parameter to navigate through large result sets; see
    pagination.has_more / pagination.next_offset in the response.

    Args:
        locale: Filter by locale (e.g. "en"; German is "de-DE")
        limit: Max pages to return, default 50, max 200
        offset: Skip N pages for pagination, default 0
    """
    return pages.list_pages(_get_client(), locale=locale, limit=limit, offset=offset)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_search_pages(query: str, locale: str | None = None) -> dict[str, Any]:
    """Search for pages in Wiki.js by query string.

    Full-text search across page content and metadata, ranked by relevance.

    Args:
        query: Search query (min 2, max 200 chars)
        locale: Filter results by locale (optional; German is "de-DE")
    """
    return pages.search_pages(_get_client(), query=query, locale=locale)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_update_page(
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    content: str | None = None,
    title: str | None = None,
    description: str | None = None,
    isPublished: bool | None = None,
    tags: list[str] | None = None,
    sourceRepo: str = "",
    sourceRef: str = "",
    summary: str = "",
    confirmContentShrink: bool = False,
    expectedUpdatedAt: str | None = None,
    localeRelations: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Update an existing page in Wiki.js.

    Identify the page by ID or path+locale. The update is partial: only the
    fields you pass are changed, everything else (including tags) stays as it
    is, so a metadata-only update such as changing isPublished needs no
    resending of the page.

    WARNING: `content`, when provided, REPLACES the page's entire body —
    there is no diff/merge, and no way to append or patch just one section.
    To fix or extend a page, fetch it first with wikijs_get_page and send
    back the full modified content, not a partial edit. A content that still
    carries the truncation marker from a truncated read is refused: re-read the
    whole page with wikijs_get_page(full=true, path=..., locale=...) first. The
    shrink guard compares against the page's untruncated length, and for a page
    over 100,000 characters it also refuses a shorter rewrite that no longer ends
    like the current page (a truncated copy whose notice was dropped).

    As a safety net against accidental wholesale overwrites (e.g. sending an
    unexpanded variable or a fragment meant to be appended), an update is
    refused when the new content is less than half the length of the page's
    current content (for pages over ~200 chars) — the error names the exact
    lengths involved. If the shrink is genuinely intended, retry the same
    call with confirmContentShrink=True.

    Args:
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required with path)
        content: New page content — REPLACES the entire page, optional
        title: New title, max 200 chars (optional)
        description: New description, max 255 chars (optional)
        isPublished: Publish/unpublish (optional)
        tags: Replace tags (optional)
        sourceRepo: Optional source repo name for page-history tracking, DB-only
            (never written into the page content/description) — see
            wikijs_get_page_history. Letters, digits, "_", "." and "-", not
            starting with "-"; anything else refuses the call.
        sourceRef: Optional source commit/tag (e.g. `git rev-parse HEAD`), DB-only.
            Same characters, plus "/" and "+".
        summary: Optional one-line summary of what changed. Logged to the local DB
            and also stored as the reason for change on the Wiki.js version.
        confirmContentShrink: Set True to confirm an intentional large content
            reduction and bypass the accidental-overwrite guard above.
        expectedUpdatedAt: Optional concurrency guard. Pass the `updatedAt` of the
            read your new content is built on (wikijs_get_page, or the
            `result.page.updatedAt` of your own previous write), exactly as
            returned, not one from a fresh read just before writing. The update is
            refused if the page's `updatedAt` differs (someone edited it in the
            meantime) or if the page returns none. Omit it (or pass an empty
            string) to keep today's behaviour (last write wins).
        localeRelations: Replace the page's translation set, e.g.
            [{"locale": "en", "path": "mcp/wikijs-plugin"}] (the WHOLE set; an empty
            list unlinks the page). Optional, a links-only update needs no content.
            Each locale must be an active locale of the wiki, otherwise nothing
            is written.
    """
    return pages.update_page(
        _get_client(),
        page_id=id,
        path=path,
        locale=locale,
        content=content,
        title=title,
        description=description,
        is_published=isPublished,
        tags=tags,
        source_repo=sourceRepo,
        source_ref=sourceRef,
        summary=summary,
        confirm_content_shrink=confirmContentShrink,
        expected_updated_at=expectedUpdatedAt,
        locale_relations=localeRelations,
    )


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
    )
)
def wikijs_delete_page(
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
) -> dict[str, Any]:
    """Delete a page from Wiki.js. It moves to the recycle bin and can be restored.

    The page disappears from the wiki but is kept in the recycle bin: list it
    with wikijs_list_deleted_pages and bring it back with wikijs_restore_page.
    Still confirm with the user first, the page is offline until restored.
    Identify the page by ID or path+locale.

    Args:
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required with path)
    """
    return pages.delete_page(_get_client(), page_id=id, path=path, locale=locale)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
)
def wikijs_move_page(
    destinationPath: str,
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    destinationLocale: str = "en",
    updateLinks: bool = False,
) -> dict[str, Any]:
    """Move a page to a new path in Wiki.js.

    Identify the source page by ID or path+locale. This changes the page
    URL — update any links pointing to the old path.

    Note: wikijs_get_page_history entries logged before a move stay filed
    under the old path (page_history is keyed by path, not page ID) — they
    won't show up when querying the new path. The same applies to verified
    refs (wikijs_get_verified_refs): a moved page counts as never verified
    and gets a full source-check on its next update.

    Args:
        destinationPath: New path for the page (e.g. "new-category/page-name")
        id: Page ID, a UUID, to move (use this OR path)
        path: Current page path (use this OR id)
        locale: Current page locale, default "en"; German is "de-DE"
        destinationLocale: Target locale, default "en"; German is "de-DE"; must be an
            active locale of the wiki, otherwise nothing is moved
        updateLinks: Also rewrite internal links that pointed to the old path
            in other pages, default False
    """
    return pages.move_page(
        _get_client(),
        page_id=id,
        path=path,
        locale=locale,
        destination_path=destinationPath,
        destination_locale=destinationLocale,
        update_links=updateLinks,
    )


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_list_page_versions(
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    limit: int = 20,
) -> dict[str, Any]:
    """List a page's version history from Wiki.js, newest first.

    This is Wiki.js's own history of every save (who, when, which fields,
    the reason), not the local source-tracking DB of wikijs_get_page_history.
    Use it to find the version to go back to after a bad update.

    Args:
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required with path)
        limit: Max versions to return, default 20, max 200
    """
    return pages.list_page_versions(_get_client(), page_id=id, path=path, locale=locale, limit=limit)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_get_page_version(
    versionId: str,
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
) -> dict[str, Any]:
    """Get one past version of a page, including its content.

    To roll a page back, read the wanted version here and send its `content`
    to wikijs_update_page (with confirmContentShrink=True if the old version
    is much shorter). A version over the read limit comes back truncated
    (`truncated: true`, with a `note`); it cannot be rolled back through the
    tools and must be restored from the Wiki.js UI instead.

    Args:
        versionId: Version ID from wikijs_list_page_versions
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required with path)
    """
    return pages.get_page_version(_get_client(), version_id=versionId, page_id=id, path=path, locale=locale)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_list_deleted_pages(locale: str = "en") -> dict[str, Any]:
    """List the pages in the Wiki.js recycle bin for one locale.

    Each entry has the pageId and versionId that wikijs_restore_page needs.

    Args:
        locale: Locale to list, default "en" (German is "de-DE")
    """
    return pages.list_deleted_pages(_get_client(), locale=locale)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
)
def wikijs_restore_page(
    pageId: str,
    versionId: str,
    path: str | None = None,
    locale: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Restore a deleted page from the recycle bin.

    Take pageId and versionId from wikijs_list_deleted_pages. By default the
    page returns to its old path; pass path/locale/title to restore it elsewhere
    (needed when the old path is taken again).

    Args:
        pageId: ID of the deleted page
        versionId: Version ID from the recycle bin entry
        path: Restore under this path instead (optional)
        locale: Restore into this locale instead (optional; German is "de-DE")
        title: Restore with this title instead (optional)
    """
    return pages.restore_page(
        _get_client(), page_id=pageId, version_id=versionId, path=path, locale=locale, title=title
    )


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_render_page(
    id: str | None = None,
    path: str | None = None,
    locale: str = "en",
) -> dict[str, Any]:
    """Queue a page to be rendered again from its source.

    Wiki.js shows the stored render, not the source. wikijs_create_page and
    wikijs_update_page (with content) queue it automatically; use this when their
    result says renderQueued is false, or after a bulk change. Takes a few
    seconds, needs the Puppeteer extension on the wiki.

    Args:
        id: Page ID, a UUID (use this OR path)
        path: Page path (use this OR id)
        locale: Page locale, default "en"; German is "de-DE" (required with path)
    """
    return pages.render_page(_get_client(), page_id=id, path=path, locale=locale)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )
)
def wikijs_list_tags(limit: int = 50, query: str | None = None) -> dict[str, Any]:
    """List the tags already in use on the wiki, most used first.

    Check this before tagging a page and reuse an existing tag instead of
    creating a variant (e.g. "sylius" vs. "Sylius"). A wiki can have hundreds of
    tags, so pass `query` to look for a specific one.

    Args:
        limit: Max tags to return, default 50, max 500
        query: Only tags containing this text, case-insensitive (optional)

    Returns:
        {"tags": [{"tag", "usageCount"}, ...], "total": number of matching tags}
    """
    return pages.list_tags(_get_client(), limit=limit, query=query)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
)
def wikijs_get_page_history(
    path: str,
    locale: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Get the change history logged for a Wiki.js page (Phase 2: source-ref tracking).

    Local-only read from a SQLite DB (~/.wikijs-plugin/wikijs-plugin.db) —
    never calls the Wiki.js API. Returns entries only for calls that were
    made with sourceRepo/sourceRef/summary set on wikijs_create_page or
    wikijs_update_page; plain edits without those parameters aren't logged.

    Args:
        path: Page path (same as passed to create_page/update_page)
        locale: Filter by locale (optional; German is "de-DE"; omit to see all locales for this path)
        limit: Max entries to return, newest first, default 20, max 200

    Returns:
        {"path": ..., "entries": [{"id", "page_path", "changed_at", "locale", "source_repo",
        "source_ref", "summary", "verified", "page_updated_at"}, ...]}
        "verified" is 1 only for entries written by wikijs_mark_verified (the page was checked
        against the source at that source_ref); entries from create/update are 0 and their
        source_ref only means "written at".
    """
    return pages.get_page_history(path=path, locale=locale, limit=limit)


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )
)
def wikijs_mark_verified(
    path: str,
    locale: str,
    sourceRepo: str,
    sourceRef: str,
    pageUpdatedAt: str,
    summary: str = "",
) -> dict[str, Any]:
    """Record that a page was checked against the source code at a given commit.

    Writes to the local SQLite history DB (~/.wikijs-plugin/wikijs-plugin.db) and
    never changes the page. The only request to Wiki.js is a read of the wiki's
    active locales, to refuse a locale the wiki does not have (the marker would
    never be found again); without credentials that check is skipped and the
    marker is still written.

    Call it only after the source-check claim check passed for this page at
    sourceRef (or after the reported findings were fixed). A sourceRef logged by
    create/update only means "written at"; this marker means "verified at" and is
    what diff-based updates start from.

    Pass the page's current updatedAt (from wikijs_get_page, read AFTER the last
    publish; wikijs_list_pages also returns it). It records which page state was
    checked: if the live updatedAt later differs, the page was edited outside the
    gated flow and the marker no longer counts.

    Args:
        path: Page path (same as passed to create_page/update_page; a leading "/" is ignored)
        locale: Page locale, e.g. "en"; German is "de-DE"; must be an active locale of
            the wiki (checked whenever credentials are configured)
        sourceRepo: Source project name (same value as used for create/update):
            letters, digits, "_", "." and "-", not starting with "-"
        sourceRef: Git commit hash or tag the page was verified against (required);
            same characters, plus "/" and "+"
        pageUpdatedAt: The page's Wiki.js updatedAt at the time of the check (required)
        summary: Optional one-line note, e.g. "baseline claim check"

    Returns:
        {"message": "..."}
    """
    try:
        client: WikiJsClient | None = _get_client()
    except MissingCredentialsError:
        # The baseline run must work without the wiki: nothing to ask, so the locale
        # is only checked for its format and the marker is written locally.
        client = None
    return pages.mark_verified(
        path=path, locale=locale, source_repo=sourceRepo, source_ref=sourceRef,
        page_updated_at=pageUpdatedAt, summary=summary, client=client,
    )


@_tool(
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
)
def wikijs_get_verified_refs(
    path: str | None = None,
    locale: str | None = None,
) -> dict[str, Any]:
    """Get the newest verified source ref per page and locale.

    Local-only read from the SQLite history DB — never calls the Wiki.js API.
    Pages that were never marked verified do not appear, including pages that
    only have a written-at sourceRef from create/update. Omit path to list every
    verified page (used by the baseline run to find what is still unchecked).
    A page also drops out when doc-check found a deviation after its newest
    verification (history summary "doc-check: finding after verification"): it
    needs a full source-check, not a diff from the old ref.

    Compare "page_updated_at" with the page's live updatedAt (wikijs_get_page or
    wikijs_list_pages): a difference means the page changed after it was checked,
    so treat it as unverified.

    Args:
        path: Page path (optional; omit to list all verified pages; a leading "/" is ignored)
        locale: Filter by locale (optional; German is "de-DE")

    Returns:
        {"entries": [{"page_path", "locale", "source_repo", "source_ref", "page_updated_at",
        "verified_at"}, ...]}
    """
    return pages.get_verified_refs(path=path, locale=locale)
