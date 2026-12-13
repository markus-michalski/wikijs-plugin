"""Business logic for the wikijs_* MCP tools: validate the input, call the client, shape the result."""
from __future__ import annotations

import sys
from typing import Any

from . import history
from .client import WikiJsClient, WikiJsError
from .validation import (
    CHARACTER_LIMIT,
    CONTENT_SHRINK_GUARD_MIN_OLD_LEN,
    CONTENT_SHRINK_GUARD_RATIO,
    CONTENT_TAIL_GUARD_CHARS,
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    validate_content,
    validate_description,
    validate_editor,
    validate_locale,
    validate_locale_relations,
    validate_page_id,
    validate_path,
    validate_source_ref,
    validate_source_repo,
    validate_tags,
    validate_title,
    validate_version_id,
)

# Wiki.js stores the reason for a change on the version; 255 characters at most.
_MAX_REASON_LENGTH = 255


def _reason(summary: str) -> str | None:
    """The caller's one-line summary, as the version's reason for change."""
    return summary.strip()[:_MAX_REASON_LENGTH] or None


def _validate_target(
    page_id: str | None, path: str | None, locale: str
) -> tuple[str | None, str | None, str]:
    """Validate how a tool names its page: an ID, a path, or both, plus the locale."""
    locale = validate_locale(locale)
    if page_id is not None:
        page_id = validate_page_id(page_id)
    if path is not None:
        path = validate_path(path)
    if page_id is None and path is None:
        raise ValueError('Either "id" or "path" must be provided')
    return page_id, path, locale


# A wiki has a handful of locales; the cap keeps a misbehaving answer from fanning out.
_MAX_PROBED_LOCALES = 10


def _active_locales_or_none(client: WikiJsClient, *, remembered_failure_ok: bool = False) -> list[str]:
    """The wiki's active locales; empty when it does not say or cannot be asked.

    Best effort: a failed lookup must never turn a miss or an empty list into a
    different error. `remembered_failure_ok` is for callers that do not need the
    wiki otherwise (see WikiJsClient.active_locales).
    """
    try:
        if remembered_failure_ok:
            return client.active_locales(remembered_failure_ok=True)
        return client.active_locales()
    except WikiJsError:
        return []


def _not_active_sentence(locale: str, active: list[str]) -> str:
    quoted = ", ".join(f'"{code}"' for code in active)
    return f'"{locale}" is not an active locale of this wiki (active: {quoted})'


def _inactive_locale_warning(client: WikiJsClient, locale: str | None) -> str | None:
    """A sentence naming the active locales when `locale` is not one of them, else None."""
    if not locale:
        return None
    active = _active_locales_or_none(client)
    if not active or locale in active:
        return None
    return _not_active_sentence(locale, active)


def _require_active_locale(
    client: WikiJsClient | None, locale: str, *, remembered_failure_ok: bool = False
) -> None:
    """Refuse a write under a locale the wiki does not have (#61).

    The page would land where nobody reads it, or a verified marker would be
    filed under a locale that doc-check never looks at. Like the read side, a
    missing or unreadable locale list lets the write through: a failed lookup
    must not block it. Raises a plain ValueError (the MCP boundary only passes
    the text of exactly that type on) before anything is written.

    The list is cached per process, so a refusal is confirmed by one fresh read
    (the locale may have been switched on since). Only a list that was read again
    can overturn the refusal; if that read fails, the first verdict stands.
    """
    if client is None:
        return
    active = _active_locales_or_none(client, remembered_failure_ok=remembered_failure_ok)
    if not active or locale in active:
        return
    client.refresh_locales()
    fresh = _active_locales_or_none(client)
    if fresh:
        if locale in fresh:
            return
        active = fresh
    raise ValueError(f"{_not_active_sentence(locale, active)}. Nothing was written; use one of the active locales.")


def _require_active_locales(client: WikiJsClient | None, relations: list[dict[str, str]] | None) -> None:
    """The same check for the locales of a page's translation links."""
    for relation in relations or []:
        try:
            _require_active_locale(client, relation["locale"])
        except ValueError as exc:
            # The caller's own `locale` may be fine; say which entry is not.
            raise ValueError(f'localeRelations entry "{relation["path"]}": {exc}') from None


def _warn_if_empty_under_inactive_locale(
    client: WikiJsClient, result: dict[str, Any], locale: str | None, *, empty: bool
) -> dict[str, Any]:
    """Add a `warning` to an empty listing for a locale the wiki does not have.

    An inactive locale has no pages, so such a listing is always empty and would
    read like "nothing there" (#59). A listing with entries is left alone, and so
    costs no extra request.
    """
    if empty:
        warning = _inactive_locale_warning(client, locale)
        if warning:
            result["warning"] = f"{warning}. The empty result does not mean the wiki has no such pages."
    return result


def _page_not_found(client: WikiJsClient, path: str, locale: str) -> ValueError:
    """The error for a page that is missing at path + locale.

    Wiki.js answers a locale it does not have ("de" in a wiki whose German
    locale is "de-DE") exactly like a missing page. In that case the message
    names the wiki's active locales and those in which this path does exist,
    so the caller can tell the two apart (#59). Only a locale outside the
    active set costs the extra lookups; they are best effort (and fetch no
    content) and never turn the miss into a different error.
    """
    message = f"Page not found at path: {path}"
    warning = _inactive_locale_warning(client, locale)
    if warning is None:
        return ValueError(message)

    message += f' (locale "{locale}"). {warning}'
    existing = []
    for code in _active_locales_or_none(client)[:_MAX_PROBED_LOCALES]:
        try:
            if client.page_exists(path, code):
                existing.append(code)
        except WikiJsError:
            continue
    if existing:
        found = ", ".join(f'"{code}"' for code in existing)
        target = "that locale" if len(existing) == 1 else "one of these locales"
        message += f". The page exists in: {found}; call again with {target}"
    return ValueError(message + ".")


def _id_for_path(client: WikiJsClient, path: str, locale: str) -> str:
    """The ID of the page at an already validated path + locale."""
    page = client.get_page_by_path(path, locale)
    if not page:
        raise _page_not_found(client, path, locale)
    return page["id"]


def _resolve_page_id(
    client: WikiJsClient, page_id: str | None, path: str | None, locale: str
) -> str:
    """The page ID from an explicit ID, or looked up by path + locale."""
    if page_id is not None:
        return validate_page_id(page_id)
    if path is None:
        raise ValueError('Either "id" or "path" must be provided')
    return _id_for_path(client, validate_path(path), validate_locale(locale))


_BRIEF_FIELDS = ("id", "path", "title", "locale", "publishState", "updatedAt")


def _page_brief(page: dict[str, Any]) -> dict[str, Any]:
    """The few fields worth echoing back. Wiki.js answers a write with the whole page
    (render, toc, settings), which would only burn the caller's context."""
    return {k: page[k] for k in _BRIEF_FIELDS if k in page}


def _brief_result(result: dict[str, Any]) -> dict[str, Any]:
    brief: dict[str, Any] = {"ok": result.get("ok", True)}
    if result.get("message"):
        brief["message"] = result["message"]
    if isinstance(result.get("page"), dict):
        brief["page"] = _page_brief(result["page"])
    return brief


def _queue_render(client: WikiJsClient, page_id: str) -> dict[str, Any]:
    """Queue a render after a content write; never fail the (already committed) write.

    Wiki.js shows the stored render, which a REST write leaves stale (an updated
    page keeps its old look, a new one is blank and invisible to search) until a
    render is queued. A failure (no Puppeteer extension, rate limit) is reported
    as a warning so the caller can retry with wikijs_render_page.
    """
    try:
        client.render_page(page_id)
    except WikiJsError as exc:
        return {
            "renderQueued": False,
            "renderWarning": f"{exc}. The page shows its old render until you run wikijs_render_page.",
        }
    return {"renderQueued": True}


def _log_history_safely(
    *, page_path: str, locale: str, source_repo: str, source_ref: str, summary: str
) -> None:
    """Best-effort page_history write.

    A local DB problem must never fail an already-successful Wiki.js
    create/update — the caller's page write has already committed by the
    time this runs, so raising here would report a false failure and invite
    a retry that duplicates/re-writes the page. See db.py's module docstring
    for why the schema itself doesn't need eager setup either.
    """
    if not (source_repo or source_ref or summary):
        return
    try:
        history.log_page_change(
            page_path=page_path, locale=locale,
            source_repo=source_repo, source_ref=source_ref, summary=summary,
        )
    except Exception as exc:  # intentionally broad — see docstring
        print(f"[wikijs-plugin] page-history logging failed: {exc}", file=sys.stderr)


def _log_update_history_safely(
    client: WikiJsClient,
    *,
    resolved_id: str,
    path: str | None,
    locale: str,
    current_page: dict[str, Any] | None,
    source_repo: str,
    source_ref: str,
    summary: str,
) -> None:
    """Resolve page_path/locale for update_page's history entry, then log it.

    Wrapped as one try/except so a failure in the path-resolution fallback
    fetch (client.get_page_by_id) is just as non-fatal as a failure in the
    DB write itself — see _log_history_safely's docstring.
    """
    if not (source_repo or source_ref or summary):
        return
    try:
        history_path = path if path is not None else (current_page or {}).get("path")
        history_locale = (current_page or {}).get("locale") or locale
        if history_path is None:
            fetched = client.get_page_by_id(resolved_id)
            if fetched:
                history_path = fetched.get("path")
                history_locale = fetched.get("locale") or history_locale
        if history_path:
            history.log_page_change(
                page_path=history_path, locale=history_locale,
                source_repo=source_repo, source_ref=source_ref, summary=summary,
            )
    except Exception as exc:  # intentionally broad — see _log_history_safely
        print(f"[wikijs-plugin] page-history logging failed: {exc}", file=sys.stderr)


def create_page(
    client: WikiJsClient,
    *,
    path: str,
    title: str,
    content: str,
    description: str,
    locale: str = "en",
    editor: str = "markdown",
    is_published: bool = True,
    tags: list[str] | None = None,
    source_repo: str = "",
    source_ref: str = "",
    summary: str = "",
    locale_relations: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    source_repo = validate_source_repo(source_repo)
    source_ref = validate_source_ref(source_ref)
    path = validate_path(path)
    title = validate_title(title)
    content = validate_content(content)
    description = validate_description(description)
    locale = validate_locale(locale)
    editor = validate_editor(editor)
    tags = validate_tags(tags or [])
    if locale_relations is not None:
        locale_relations = validate_locale_relations(locale_relations)
    _require_active_locale(client, locale)
    _require_active_locales(client, locale_relations)

    page = client.create_page(
        path=path,
        title=title,
        content=content,
        description=description,
        locale=locale,
        editor=editor,
        is_published=is_published,
        tags=tags,
        reason=_reason(summary),
        locale_relations=locale_relations,
    )

    _log_history_safely(page_path=path, locale=locale, source_repo=source_repo, source_ref=source_ref, summary=summary)

    return {
        "message": f"Page created successfully at /{path}",
        "page": {"id": page["id"], "path": page["path"], "title": page["title"]},
        **_queue_render(client, page["id"]),
    }


def get_page(
    client: WikiJsClient,
    *,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    full: bool = False,
) -> dict[str, Any]:
    """`full` returns the content untruncated, by id or by path."""
    page_id, path, locale = _validate_target(page_id, path, locale)

    if page_id is not None:
        page = client.get_page_by_id(page_id, full=True) if full else client.get_page_by_id(page_id)
    else:
        page = (
            client.get_page_by_path(path, locale, full=True)  # type: ignore[arg-type]
            if full
            else client.get_page_by_path(path, locale)  # type: ignore[arg-type]
        )
    if not page:
        if path is not None and page_id is None:
            raise _page_not_found(client, path, locale)
        raise ValueError(f"Page not found with ID: {page_id}")

    return {
        "id": page["id"],
        "path": page["path"],
        "title": page["title"],
        "description": page.get("description"),
        "content": page.get("content"),
        "contentType": page.get("contentType"),
        "isPublished": page.get("isPublished"),
        "publishState": page.get("publishState"),
        "locale": page.get("locale"),
        "localeRelations": page.get("localeRelations") or [],
        "createdAt": page.get("createdAt"),
        "updatedAt": page.get("updatedAt"),
        # True when content over the read limit was cut (#40). A truncated read
        # must be re-fetched with full=true before it is edited or verified; it
        # must never be written back (validate_content refuses it).
        "truncated": bool(page.get("truncated")),
        "originalLength": page.get("originalLength"),
    }


def list_pages(
    client: WikiJsClient,
    *,
    locale: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    publish_state: bool = True,
) -> dict[str, Any]:
    if locale is not None:
        locale = validate_locale(locale)
    if not (1 <= limit <= MAX_PAGE_LIMIT):
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    result = client.list_pages(locale, limit, offset, publish_state=publish_state)
    pages, total = result["pages"], result["total"]

    page_list = [
        {
            "id": p["id"],
            "path": p["path"],
            "title": p["title"],
            "description": p.get("description"),
            "locale": p["locale"],
            "isPublished": p.get("isPublished"),
            "tags": p.get("tags") or [],
            "updatedAt": p.get("updatedAt"),
        }
        for p in pages
    ]

    has_more = offset + len(page_list) < total
    pagination = {"limit": limit, "offset": offset, "total_count": total, "has_more": has_more}
    if has_more:
        pagination["next_offset"] = offset + len(page_list)

    return _warn_if_empty_under_inactive_locale(
        client, {"pages": page_list, "pagination": pagination}, locale, empty=not page_list
    )


def search_pages(client: WikiJsClient, *, query: str, locale: str | None = None) -> dict[str, Any]:
    if not (2 <= len(query) <= 200):
        raise ValueError("Search query must be between 2 and 200 characters")
    if locale is not None:
        locale = validate_locale(locale)

    results = client.search_pages(query, locale)
    found = {
        "totalHits": results["totalHits"],
        "suggestions": results.get("suggestions", []),
        "results": [
            {
                "id": r["id"],
                "title": r["title"],
                "path": r["path"],
                "description": r.get("description"),
                "locale": r["locale"],
            }
            for r in results["results"]
        ],
    }
    return _warn_if_empty_under_inactive_locale(client, found, locale, empty=not found["results"])


def _guard_against_content_shrink(*, new_content: str, old_content: str, confirmed: bool) -> None:
    """Refuse an update whose `content` looks like an accidental wholesale overwrite.

    wikijs_update_page's `content` REPLACES the entire page — there is no
    diff/merge. A caller that means to fix one section but accidentally
    passes only that fragment (an unexpanded shell substitution, a truncated
    variable, a partial edit meant to be appended rather than to replace
    everything) silently wipes the rest of the page with no warning and no
    undo from the API's perspective. Genuine, intentional shrinks (trimming a
    bloated page) are rare — one explicit confirmContentShrink=true is a
    small price for catching the accidental case by default.
    """
    if confirmed:
        return
    old_len = len(old_content)
    if old_len < CONTENT_SHRINK_GUARD_MIN_OLD_LEN:
        return
    if len(new_content) >= old_len * CONTENT_SHRINK_GUARD_RATIO:
        _guard_against_lost_tail(new_content=new_content, old_content=old_content)
        return
    raise ValueError(
        f"Refusing update: new content ({len(new_content)} chars) is less than "
        f"{CONTENT_SHRINK_GUARD_RATIO:.0%} of the current page's content "
        f"({old_len} chars). wikijs_update_page's content REPLACES the whole page — "
        "there is no diff/merge. This looks like an accidental partial overwrite "
        "rather than an intentional rewrite. If the shrink is intentional, retry "
        # MCP-facing parameter name (camelCase), not the Python kwarg below —
        # this text goes back to the calling LLM as the tool error result.
        "with confirmContentShrink=true."
    )


def _guard_against_lost_tail(*, new_content: str, old_content: str) -> None:
    """Refuse a shorter rewrite of a page over the read limit that lost its ending.

    A page that large is only ever read cut off at its end. If the caller drops the
    notice and writes that copy back, the 50 % ratio check cannot see it for pages
    under twice the limit (100k of 150k is 67 %). A genuine edit keeps the ending of
    the page, a cut copy never has it.
    """
    old_len = len(old_content)
    if old_len <= CHARACTER_LIMIT or len(new_content) >= old_len:
        return
    tail = old_content.rstrip()[-CONTENT_TAIL_GUARD_CHARS:]
    if tail in new_content:
        return
    raise ValueError(
        f"Refusing update: the page is {old_len} chars, above the read limit of "
        f"{CHARACTER_LIMIT}, and the new content ({len(new_content)} chars) is shorter and "
        "no longer ends like the current page. That looks like a truncated read written "
        "back without its notice. Re-read the whole page with "
        "wikijs_get_page(full=true, path=..., locale=...) and edit that text. If you "
        "really mean to cut the end of the page, retry with confirmContentShrink=true."
    )


def _guard_against_stale_update(*, expected: str, current: str | None) -> None:
    """Refuse an update when the page changed since the caller read it (#41).

    `expected` is the updatedAt the caller saw (from wikijs_get_page or from the
    result of its own earlier write); `current` is the page's updatedAt now. They
    differ when someone edited the page in between — wikijs_update_page's content
    REPLACES the whole page, so proceeding would overwrite that edit with no
    signal. The strings are compared exactly as the API returned them, no time
    parsing. When the page carries no updatedAt the guard cannot do its job, so it
    refuses rather than silently switching itself off.
    """
    if current is None:
        raise ValueError(
            "Refusing update: expectedUpdatedAt was given but the page returned no "
            "updatedAt, so the check cannot verify anything. Retry without "
            "expectedUpdatedAt to overwrite regardless."
        )
    if expected == current:
        return
    raise ValueError(
        f"Refusing update: the page changed since you read it (expectedUpdatedAt "
        f"{expected!r}, current updatedAt {current!r}). Someone edited it in the "
        "meantime. Re-read it with wikijs_get_page (full=true, path, locale for a page "
        "over 100,000 characters), redo your change on the current content, then retry."
    )


def update_page(
    client: WikiJsClient,
    *,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    content: str | None = None,
    title: str | None = None,
    description: str | None = None,
    is_published: bool | None = None,
    tags: list[str] | None = None,
    source_repo: str = "",
    source_ref: str = "",
    summary: str = "",
    confirm_content_shrink: bool = False,
    expected_updated_at: str | None = None,
    locale_relations: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    source_repo = validate_source_repo(source_repo)
    source_ref = validate_source_ref(source_ref)
    page_id, path, locale = _validate_target(page_id, path, locale)
    # An empty string means "not given" (an LLM may pass "" for no value).
    expected_updated_at = (expected_updated_at or "").strip() or None
    if content is not None:
        content = validate_content(content)
    if title is not None:
        title = validate_title(title)
    if description is not None:
        description = validate_description(description)
    if tags is not None:
        tags = validate_tags(tags)
    if locale_relations is not None:
        locale_relations = validate_locale_relations(locale_relations)
        _require_active_locales(client, locale_relations)

    resolved_id = page_id
    current_page: dict[str, Any] | None = None

    # Wiki.js 3 updates are partial (PATCH): title/description/tags need no
    # fetch-and-resend. The current page is fetched only to guard against an
    # accidental content overwrite (compared untruncated, full=True, #40) or a
    # concurrent edit (expectedUpdatedAt, #41). A metadata-only update with
    # neither guard needs no fetch at all.
    need_full = content is not None
    need_current = need_full or expected_updated_at is not None

    if resolved_id is None and path is not None:
        current_page = (
            client.get_page_by_path(path, locale, full=True)
            if need_full
            else client.get_page_by_path(path, locale)
        )
        if not current_page:
            raise _page_not_found(client, path, locale)
        resolved_id = current_page["id"]

    if resolved_id is None:
        raise ValueError("Could not resolve page ID")

    if need_current and current_page is None:
        current_page = client.get_page_by_id(resolved_id, full=need_full)
        if not current_page:
            raise ValueError(f"Page not found with ID: {resolved_id}")

    if expected_updated_at is not None and current_page is not None:
        _guard_against_stale_update(
            expected=expected_updated_at, current=current_page.get("updatedAt")
        )

    if content is not None:
        _guard_against_content_shrink(
            new_content=content,
            # "" (not missing) if the API response ever omits the field —
            # treated as an empty page, so the guard fails open rather than
            # blocking on data it can't actually compare.
            old_content=(current_page or {}).get("content") or "",
            confirmed=confirm_content_shrink,
        )

    result = client.update_page(
        page_id=resolved_id,
        content=content,
        title=title,
        description=description,
        is_published=is_published,
        tags=tags,
        reason=_reason(summary),
        locale_relations=locale_relations,
    )

    _log_update_history_safely(
        client, resolved_id=resolved_id, path=path, locale=locale, current_page=current_page,
        source_repo=source_repo, source_ref=source_ref, summary=summary,
    )

    rendered = _queue_render(client, resolved_id) if content is not None else {}
    return {"message": f"Page {resolved_id} updated successfully", "result": _brief_result(result), **rendered}


def get_page_history(*, path: str, locale: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Read-only: past wikijs_create_page/update_page calls logged for a page.

    Pure local DB read — takes no WikiJsClient, never touches the Wiki.js API.

    Deliberately does NOT run `path` through validate_path()'s charset/dots
    restrictions: those exist to keep bad data out of Wiki.js on writes, but
    here `path` is only a parameterized SQLite lookup key (no injection
    surface) for a page that may already exist with a path validate_path
    would reject today (e.g. containing a dot, or non-ASCII characters) —
    logged via an ID-based update, whose page_path comes verbatim from
    Wiki.js's own API response, not through this validator. Only bounds-check
    length so an absurd input still fails fast.
    """
    if not (1 <= len(path) <= 500):
        raise ValueError("Path must be between 1 and 500 characters")
    if locale is not None:
        locale = validate_locale(locale)
    if not (1 <= limit <= 200):
        raise ValueError("limit must be between 1 and 200")
    return {"path": path, "entries": history.get_page_history(path, locale=locale, limit=limit)}


def _normalize_verification_path(path: str) -> str:
    """Normalize a page path used as a verification lookup key.

    The URL form "/mcp/foo" and the API form "mcp/foo" must map to the same row,
    otherwise a verified page keeps showing up as unchecked. Like get_page_history,
    this deliberately skips validate_path's charset rule (a page reached through an
    ID-based update can have a live path validate_path would reject), but it still
    rejects the shapes that would only ever create orphan keys.
    """
    path = path.strip()
    # "//" is checked before the one leading "/" is dropped, so "//foo" is rejected
    # instead of being stored as the orphan key "/foo".
    if ".." in path or "//" in path:
        raise ValueError('Path must not contain ".." or "//"')
    path = path.removeprefix("/")
    if not (1 <= len(path) <= 500):
        raise ValueError("Path must be between 1 and 500 characters")
    if path.endswith("/") or any(ch.isspace() for ch in path):
        raise ValueError("Path must not end with a slash or contain whitespace")
    return path


def mark_verified(
    *,
    path: str,
    locale: str,
    source_repo: str,
    source_ref: str,
    page_updated_at: str,
    summary: str = "",
    client: WikiJsClient | None = None,
) -> dict[str, Any]:
    """Record that a page was checked against the source at source_ref.

    Never rewrites the page, so the baseline run can mark passing pages without
    touching Wiki.js. With a client, the locale must be one the wiki has (a
    marker under another locale would never be found again); without one,
    nothing is asked and the marker is only written locally, as doc-check does
    for pages it has just read.
    """
    path = _normalize_verification_path(path)
    locale = validate_locale(locale)
    # Before the wiki is asked: a call that is invalid anyway must not cost a request.
    history.require_verification_fields(source_repo, source_ref, page_updated_at)
    _require_active_locale(client, locale, remembered_failure_ok=True)
    history.mark_verified(
        page_path=path, locale=locale, source_repo=source_repo,
        source_ref=source_ref, page_updated_at=page_updated_at, summary=summary,
    )
    return {"message": f"Marked /{path} ({locale}) as verified at {source_ref.strip()}"}


def get_verified_refs(*, path: str | None = None, locale: str | None = None) -> dict[str, Any]:
    """Read-only: newest verified ref per page and locale (all pages when path is omitted).

    Pages with a doc-check finding newer than their verification are omitted.
    """
    if path is not None:
        path = _normalize_verification_path(path)
    if locale is not None:
        locale = validate_locale(locale)
    return {"entries": history.get_verified_refs(page_path=path, locale=locale)}


def delete_page(
    client: WikiJsClient, *, page_id: str | None = None, path: str | None = None, locale: str = "en"
) -> dict[str, Any]:
    page_id, path, locale = _validate_target(page_id, path, locale)
    if page_id is None:
        page_id = _id_for_path(client, path, locale)  # type: ignore[arg-type]

    result = client.delete_page(page_id)
    return {
        "message": f"Page {page_id} deleted (moved to the recycle bin; wikijs_restore_page brings it back)",
        "result": result,
    }


def move_page(
    client: WikiJsClient,
    *,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    destination_path: str,
    destination_locale: str = "en",
    update_links: bool = False,
) -> dict[str, Any]:
    destination_locale = validate_locale(destination_locale)
    destination_path = validate_path(destination_path)
    page_id, path, locale = _validate_target(page_id, path, locale)
    _require_active_locale(client, destination_locale)

    source_path = path
    if page_id is None:
        page_id = _id_for_path(client, source_path, locale)  # type: ignore[arg-type]

    result = client.move_page(page_id, destination_path, destination_locale, update_links=update_links)
    return {
        "message": "Page moved successfully",
        "from": source_path or f"ID: {page_id}",
        "to": destination_path,
        "destinationLocale": destination_locale,
        "result": _brief_result(result),
    }


def _author_name(entry: dict[str, Any]) -> str:
    return (entry.get("author") or {}).get("name") or ""


def _version_summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "action": entry.get("action"),
        "versionDate": entry.get("versionDate"),
        "changedFields": entry.get("changedFields") or [],
        "reason": entry.get("reason") or "",
        "author": _author_name(entry),
        "path": entry.get("path"),
        "title": entry.get("title"),
        "via": entry.get("via"),
    }


def list_page_versions(
    client: WikiJsClient,
    *,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
    limit: int = 20,
) -> dict[str, Any]:
    """Wiki.js's own version history of a page, newest first (not the local page_history DB)."""
    if not (1 <= limit <= MAX_PAGE_LIMIT):
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
    resolved_id = _resolve_page_id(client, page_id, path, locale)
    versions = client.list_versions(resolved_id)
    return {
        "pageId": resolved_id,
        "total": len(versions),
        "versions": [_version_summary(v) for v in versions[:limit]],
    }


def get_page_version(
    client: WikiJsClient,
    *,
    version_id: str,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
) -> dict[str, Any]:
    """One past version with its content, e.g. to roll a page back via update_page."""
    version_id = validate_version_id(version_id)
    resolved_id = _resolve_page_id(client, page_id, path, locale)
    version = client.get_version(resolved_id, version_id)
    if not version:
        raise ValueError(f"Version not found: {version_id}")
    meta = version.get("meta") or {}
    truncated = bool(version.get("truncated"))
    result: dict[str, Any] = {
        **_version_summary(version),
        "content": version.get("content"),
        "description": meta.get("description"),
        "tags": meta.get("tags") or [],
        "publishState": meta.get("publishState"),
        "truncated": truncated,
        "originalLength": version.get("originalLength"),
    }
    if truncated:
        # The content is cut and carries the truncation marker, so update_page
        # would refuse it — rolling such a version back through the tools cannot
        # work. Say so plainly rather than hand back a body that silently fails
        # the write (#40, rollback criterion).
        result["note"] = (
            "This version is larger than the read limit and is shown truncated. "
            "It cannot be rolled back through wikijs_update_page (the truncated text "
            "would be refused). Restore it from the Wiki.js UI instead."
        )
    return result


def list_deleted_pages(client: WikiJsClient, *, locale: str = "en") -> dict[str, Any]:
    """Pages in the recycle bin for one locale."""
    locale = validate_locale(locale)
    deleted = client.list_deleted(locale)
    listing: dict[str, Any] = {
        "pages": [
            {
                "pageId": d["pageId"],
                "versionId": d["versionId"],
                "path": d.get("path"),
                "title": d.get("title"),
                "locale": d.get("locale"),
                "deletedAt": d.get("deletedAt"),
                "deletedBy": (d.get("deletedBy") or {}).get("name") or "",
            }
            for d in deleted
        ]
    }
    return _warn_if_empty_under_inactive_locale(client, listing, locale, empty=not deleted)


def restore_page(
    client: WikiJsClient,
    *,
    page_id: str,
    version_id: str,
    path: str | None = None,
    locale: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Bring a deleted page back (pageId and versionId come from list_deleted_pages)."""
    page_id = validate_page_id(page_id)
    version_id = validate_version_id(version_id)
    if path is not None:
        path = validate_path(path)
    if locale is not None:
        locale = validate_locale(locale)
    if title is not None:
        title = validate_title(title)
    result = client.restore_page(page_id, version_id, path=path, locale=locale, title=title)
    page = _page_brief(result.get("page") or {})
    # A restored page comes back with an empty render (blank to readers and invisible to search).
    return {
        "message": f"Page {page_id} restored from the recycle bin",
        "page": page,
        **_queue_render(client, page_id),
    }


def list_tags(client: WikiJsClient, *, limit: int = 50, query: str | None = None) -> dict[str, Any]:
    """Tags in use on the site, most used first — reuse these instead of inventing variants.

    A wiki can carry hundreds of tags, so the list is capped (`limit`) and can be narrowed
    with a case-insensitive substring (`query`). `total` counts all matches.
    """
    if not (1 <= limit <= 500):
        raise ValueError("limit must be between 1 and 500")
    tags = client.list_tags()
    if query:
        needle = query.lower()
        tags = [t for t in tags if needle in str(t.get("tag", "")).lower()]
    ordered = sorted(tags, key=lambda t: t.get("usageCount", 0), reverse=True)
    return {"tags": ordered[:limit], "total": len(ordered)}


def render_page(
    client: WikiJsClient,
    *,
    page_id: str | None = None,
    path: str | None = None,
    locale: str = "en",
) -> dict[str, Any]:
    """Queue a page to be rendered again from its source (see _queue_render)."""
    resolved_id = _resolve_page_id(client, page_id, path, locale)
    result = client.render_page(resolved_id)
    return {"message": result.get("message") or "Page queued for rendering.", "pageId": resolved_id}
