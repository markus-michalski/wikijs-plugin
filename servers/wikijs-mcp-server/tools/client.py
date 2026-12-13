"""Wiki.js 3 REST API client."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from .validation import CHARACTER_LIMIT, TRUNCATION_MARKER

API_TIMEOUT = 30.0

# The search endpoint caps `limit` at 100.
_SEARCH_CHUNK = 100

# An unattended run is long, so a single transient failure must not abort it. What may
# be replayed depends on whether the first try could already have changed something:
# - reads are always safe to replay;
# - a PUT or DELETE is replayed only on a status that says the server did not process it
#   (429, 503). After a timeout, 502 or 504 it may have, and the replay of a delete would
#   answer 404 and report a successful delete as an error;
# - a POST is never replayed (it could create a page twice);
# - a refused connection is replayed for every method: nothing was sent.
MAX_RETRIES = 3
BACKOFF_BASE = 0.5  # seconds, doubled each retry: 0.5, 1.0, 2.0
MAX_BACKOFF = 30.0  # cap for the backoff and for a hostile Retry-After header
_UNPROCESSED_STATUS = frozenset({429, 503})
_RETRY_STATUS = _UNPROCESSED_STATUS | {502, 504}
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_REPLAYABLE_WRITES = frozenset({"PUT", "DELETE"})
# A rejected login fails every request, not just one page. A 403 is not listed: Wiki.js
# grants read access per group and path, so one page can be forbidden while the rest is fine.
_SYSTEMIC_STATUS = frozenset({401})
_LOCALES_RETRY_AFTER = 60.0
# A status that still comes back after every retry says the wiki is down or limiting us for
# every page (a proxy in front of a stopped container, a rate limit), not that one page is
# bad. 504 is left out: a single very large page can time out at the gateway on its own.
_STILL_DOWN_STATUS = frozenset({429, 502, 503})


class WikiJsError(Exception):
    """Raised when a Wiki.js API request fails.

    `status_code` is the HTTP status when the wiki answered. `systemic` marks a failure
    that will hit every request (a rejected login, an unreachable wiki), as opposed to
    one that may concern a single page, so a long run knows when to stop instead of
    marking every remaining page as unreadable.
    """

    def __init__(
        self, message: str, *, status_code: int | None = None, systemic: bool = False
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.systemic = systemic or status_code in _SYSTEMIC_STATUS


def path_hash(path: str) -> str:
    """Hash a page path the way Wiki.js 3 does (cyrb53, `generatePathHash` upstream).

    Wiki.js 3 addresses a page by the hash of its path, not by the path itself:
    ``GET /pages/{hash}?path=...&locale=...``. The hash runs over UTF-16 code
    units, exactly like the JavaScript original.
    """
    mask = 0xFFFFFFFF

    def imul(a: int, b: int) -> int:
        return ((a & mask) * (b & mask)) & mask

    h1, h2 = 0xDEADBEEF, 0x41C6CE57
    units = (path.removeprefix("/") or "home").encode("utf-16-le")
    for i in range(0, len(units), 2):
        ch = units[i] | (units[i + 1] << 8)
        h1 = imul(h1 ^ ch, 2654435761)
        h2 = imul(h2 ^ ch, 1597334677)
    h1 = imul(h1 ^ (h1 >> 16), 2246822507)
    h1 ^= imul(h2 ^ (h2 >> 13), 3266489909)
    h2 = imul(h2 ^ (h2 >> 16), 2246822507)
    h2 ^= imul(h1 ^ (h1 >> 13), 3266489909)
    return format(4294967296 * (2097151 & h2) + (h1 & mask), "x")


class WikiJsClient:
    """Thin client for the Wiki.js 3 page API (`/_api/sites/:siteId/pages`)."""

    def __init__(
        self,
        base_url: str,
        api_token: str,
        timeout: float = API_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
        site_id: str | None = None,
        max_retries: int = MAX_RETRIES,
        backoff_base: float = BACKOFF_BASE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._hostname = urlsplit(self._base_url).hostname or ""
        self._site_id = site_id or None
        # An ID the caller set (WIKIJS_SITE_ID) rather than one found via the hostname.
        self._site_id_is_explicit = bool(site_id)
        # The `site` object of /_api/bootstrap, kept once it names a site.
        self._site_info: dict[str, Any] | None = None
        # The site object read for the locales when the site ID was given explicitly.
        self._locales_source: dict[str, Any] | None = None
        self._locales_failure: tuple[float, str, int | None, bool] | None = None
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        # Injectable so tests neither sleep nor wait on the wall clock.
        self._sleep = sleep
        self._client = httpx.Client(
            # No fixed Content-Type: httpx sets application/json itself when a JSON
            # body is sent, and Wiki.js rejects a bodyless request (DELETE) that
            # declares it ("Body cannot be empty").
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Send a request to ``{base_url}/_api{path}``; raise on any HTTP error except 404.

        A failed try is repeated a bounded number of times (see the notes at
        ``MAX_RETRIES`` for what may be replayed), waiting a ``Retry-After`` the server
        gives or an exponential backoff otherwise.
        """
        url = f"{self._base_url}/_api{path}"
        verb = method.upper()
        attempt = 0
        while True:
            try:
                response = self._client.request(method, url, params=params, json=json)
            except httpx.TimeoutException as exc:
                # A timeout while connecting sent nothing; one while reading may have been processed.
                if (
                    isinstance(exc, httpx.ConnectTimeout) or verb in _READ_METHODS
                ) and attempt < self._max_retries:
                    self._sleep(self._backoff(attempt, None))
                    attempt += 1
                    continue
                # Nothing answered while connecting, after every try: it holds for any page.
                # A read timeout may be one slow page and stays a failure of that request.
                raise WikiJsError(
                    "Request timed out. Please try again.",
                    systemic=isinstance(exc, httpx.ConnectTimeout),
                ) from exc
            except httpx.ConnectError as exc:
                if attempt < self._max_retries:
                    self._sleep(self._backoff(attempt, None))
                    attempt += 1
                    continue
                raise WikiJsError(f"Wiki.js API request failed: {exc}", systemic=True) from exc
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise WikiJsError(f"Wiki.js API request failed: {exc}") from exc

            if attempt < self._max_retries and self._worth_replaying(verb, response.status_code):
                self._sleep(self._backoff(attempt, response.headers.get("Retry-After")))
                attempt += 1
                continue

            if response.status_code >= 400 and response.status_code != 404:
                # Reaching this with a status that is worth replaying means the retries ran out.
                raise WikiJsError(
                    self._describe_error(response),
                    status_code=response.status_code,
                    systemic=response.status_code in _STILL_DOWN_STATUS
                    and self._worth_replaying(verb, response.status_code),
                )
            return response

    @staticmethod
    def _worth_replaying(verb: str, status: int) -> bool:
        """Whether a request that got this status may be sent again."""
        if verb in _READ_METHODS:
            return status in _RETRY_STATUS
        if verb in _REPLAYABLE_WRITES:
            return status in _UNPROCESSED_STATUS
        return False

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        """Seconds to wait before the next try: the server's Retry-After if it sent one,
        otherwise an exponential backoff. Capped so a bad header cannot stall the run."""
        explicit = self._retry_after_seconds(retry_after)
        delay = explicit if explicit is not None else self._backoff_base * (2**attempt)
        return min(delay, MAX_BACKOFF)

    @staticmethod
    def _retry_after_seconds(value: str | None) -> float | None:
        """A Retry-After header as seconds: delta-seconds or an HTTP date; None if absent
        or unparseable (then the exponential backoff is used)."""
        if not value:
            return None
        value = value.strip()
        # isascii: httpx decodes headers as latin-1, and "²".isdigit() is True
        # although float() cannot read it.
        if value.isascii() and value.isdigit():
            return float(value)
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None:  # older stdlib returned None for an invalid date
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Like `_send`, but 404 is an error too and the JSON body is returned."""
        response = self._send(method, path, **kwargs)
        if response.status_code == 404:
            raise WikiJsError(self._describe_error(response), status_code=404)
        if response.status_code == 204 or not response.content:
            return {"ok": True}
        return self._json(response)

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        """Decode the JSON body, or raise a WikiJsError naming the status and content type.

        A proxy login or maintenance page answers 200 with HTML; a bare `response.json()`
        would surface that only as an opaque JSON decode error.
        """
        try:
            return response.json()
        except ValueError as exc:
            content_type = response.headers.get("content-type") or "unknown"
            raise WikiJsError(
                f"Wiki.js returned a non-JSON response (HTTP {response.status_code}, "
                f"content type {content_type}). This usually means a proxy login or "
                "maintenance page was served instead of the API."
            ) from exc

    @staticmethod
    def _describe_error(response: httpx.Response) -> str:
        message = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                message = str(body.get("message") or body.get("error") or "")
        except ValueError:
            pass
        suffix = f": {message}" if message else ""
        return f"Wiki.js API error (HTTP {response.status_code}){suffix}"

    def _bootstrap_site(self) -> dict[str, Any]:
        """The `site` of `/_api/bootstrap` for this hostname.

        Kept only once it names a site, so a wiki that was not ready is asked again.
        """
        if self._site_info is not None:
            return self._site_info
        data = self._request("GET", "/bootstrap", params={"hostname": self._hostname})
        site = data.get("site") if isinstance(data, dict) else None
        if not isinstance(site, dict):
            return {}
        if site.get("id"):
            self._site_info = site
        return site

    def _locale_source(self) -> dict[str, Any]:
        """The site object that carries the locales.

        With an explicit site ID it is that very site (`/_api/sites/{id}`): the
        hostname may match no site or another one, which is why the ID was set.
        A 404 or 403 is remembered as "no answer", so a wiki that does not tell costs one
        request per process, not one per miss. Other failures are raised and tried
        again on the next miss.
        """
        if self._locales_source is not None:
            return self._locales_source
        if not self._site_id_is_explicit:
            return self._bootstrap_site()
        try:
            data = self._request("GET", f"/sites/{self._site_id}")
        except WikiJsError as exc:
            # 403: the token may not read the site object; that holds for every miss.
            if exc.status_code not in (403, 404):
                raise
            data = {}
        self._locales_source = data if isinstance(data, dict) else {}
        return self._locales_source

    def refresh_locales(self) -> None:
        """Forget the cached locales, so the next `active_locales()` asks the wiki again.

        A locale switched on while this process runs is unknown until then. The
        site ID, once resolved, stays.
        """
        self._site_info = None
        self._locales_source = None
        self._locales_failure = None

    def active_locales(self, *, remembered_failure_ok: bool = False) -> list[str]:
        """The locales the wiki has switched on (e.g. ["en", "de-DE"]).

        Empty when the wiki does not say. Read once per client, from the site with
        the explicit ID if one was given, otherwise from `/_api/bootstrap`.
        A failed read is remembered for `_LOCALES_RETRY_AFTER` seconds. It is
        only used when the caller passes `remembered_failure_ok=True`: a caller
        that is local anyway (marking a page as verified) then does not wait for
        a timeout once per page while the wiki is down. Every other caller asks
        again, so a wiki that is back is not ignored.
        """
        if self._locales_failure is not None:
            failed_at, message, status_code, systemic = self._locales_failure
            if time.monotonic() - failed_at >= _LOCALES_RETRY_AFTER:
                self._locales_failure = None
            elif remembered_failure_ok:
                # A new error each time: re-raising one object chains tracebacks and contexts.
                raise WikiJsError(message, status_code=status_code, systemic=systemic)
        try:
            source = self._locale_source()
        except WikiJsError as exc:
            self._locales_failure = (time.monotonic(), str(exc), exc.status_code, exc.systemic)
            raise
        self._locales_failure = None
        locales = source.get("locales")
        active = locales.get("active") if isinstance(locales, dict) else None
        if not isinstance(active, list):
            return []
        return [code for code in active if isinstance(code, str)]

    @property
    def site_id(self) -> str:
        """The site this client talks to, resolved once via `/_api/bootstrap`."""
        if self._site_id is None:
            site = self._bootstrap_site()
            if not site.get("id"):
                raise WikiJsError(
                    f"Wiki.js returned no site for hostname '{self._hostname}'. "
                    "Check WIKIJS_API_URL, or set WIKIJS_SITE_ID explicitly."
                )
            self._site_id = site["id"]
        return self._site_id

    def _pages_path(self, suffix: str = "") -> str:
        return f"/sites/{self.site_id}/pages{suffix}"

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def list_pages(
        self,
        locale: str | None = None,
        limit: int = 100,
        offset: int = 0,
        publish_state: bool = True,
    ) -> dict[str, Any]:
        """List pages. Wiki.js 3's list route is a stub, so this pages through search.

        Search results carry no publish state, so the drafts are fetched with a second,
        `publishState=draft` filtered search and used to set `isPublished` on each entry.
        That scan covers every draft on each call, so a caller that walks the whole wiki
        chunk by chunk and does not need `isPublished` passes `publish_state=False`.
        """
        pages, total = self._search_listing(locale, offset, limit)
        if publish_state:
            drafts = {
                p["id"] for p in self._search_listing(locale, 0, None, publish_state="draft")[0]
            }
            for page in pages:
                page["isPublished"] = page["id"] not in drafts
        return {"pages": pages, "total": total}

    def _search_listing(
        self,
        locale: str | None,
        offset: int,
        limit: int | None,
        publish_state: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Collect search hits from `offset`, up to `limit` (None = all), 100 per request."""
        pages: list[dict[str, Any]] = []
        total = 0
        while limit is None or len(pages) < limit:
            chunk = _SEARCH_CHUNK if limit is None else min(_SEARCH_CHUNK, limit - len(pages))
            params: dict[str, Any] = {"limit": chunk, "offset": offset + len(pages)}
            if locale:
                params["locales"] = locale
            if publish_state:
                params["publishState"] = publish_state
            data = self._request("GET", self._pages_path("/search"), params=params)
            results = data.get("results") or []
            total = data.get("totalHits", offset + len(pages) + len(results))
            pages.extend(self._normalize(r) for r in results)
            if not results or offset + len(pages) >= total:
                break
        return pages, total

    def get_page_by_id(self, page_id: str, *, full: bool = False) -> dict[str, Any] | None:
        """`full` keeps content above CHARACTER_LIMIT (e.g. for the update guard)."""
        response = self._send(
            "GET", self._pages_path(f"/{page_id}"), params={"withContent": "true"}
        )
        return self._page_from_response(response, full=full)

    def get_page_by_path(
        self, path: str, locale: str = "en", *, full: bool = False
    ) -> dict[str, Any] | None:
        """`full` keeps content above CHARACTER_LIMIT, for callers that must see all of it."""
        response = self._send(
            "GET",
            self._pages_path(f"/{path_hash(path)}"),
            params={"path": path, "locale": locale, "withContent": "true"},
        )
        return self._page_from_response(response, full=full)

    def page_exists(self, path: str, locale: str) -> bool:
        """Whether a page exists at path + locale, without downloading its content."""
        response = self._send(
            "GET",
            self._pages_path(f"/{path_hash(path)}"),
            params={"path": path, "locale": locale, "withContent": "false"},
        )
        return response.status_code != 404

    def search_pages(self, search_query: str, locale: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"query": search_query, "limit": _SEARCH_CHUNK}
        if locale:
            params["locales"] = locale
        data = self._request("GET", self._pages_path("/search"), params=params)
        results = [self._normalize(r) for r in data.get("results") or []]
        return {
            "results": results,
            "suggestions": data.get("suggestions") or [],
            "totalHits": data.get("totalHits", len(results)),
        }

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create_page(
        self,
        *,
        path: str,
        title: str,
        content: str,
        description: str,
        locale: str,
        editor: str,
        is_published: bool,
        tags: list[str],
        reason: str | None = None,
        locale_relations: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "path": path,
            "title": title,
            "content": content,
            "description": description,
            "locale": locale,
            "editor": editor,
            "publishState": self._publish_state(is_published),
            "tags": tags,
        }
        if reason:
            body["reasonForChange"] = reason
        if locale_relations is not None:
            body["localeRelations"] = locale_relations
        data = self._request("POST", self._pages_path(), json=body)
        return data["page"]

    def update_page(
        self,
        *,
        page_id: str,
        content: str | None = None,
        title: str | None = None,
        description: str | None = None,
        is_published: bool | None = None,
        tags: list[str] | None = None,
        reason: str | None = None,
        locale_relations: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Partial update (PATCH): only the fields passed are sent and changed.

        `reason` is recorded on the page version this save produces; it is not a
        change by itself.
        """
        body: dict[str, Any] = {}
        if content is not None:
            body["content"] = content
        if title is not None:
            body["title"] = title
        if description is not None:
            body["description"] = description
        if is_published is not None:
            body["publishState"] = self._publish_state(is_published)
        if tags is not None:
            body["tags"] = tags
        if locale_relations is not None:
            body["localeRelations"] = locale_relations
        if not body:
            raise WikiJsError("Nothing to update: pass at least one field to change.")
        if reason:
            body["reasonForChange"] = reason
        return self._request("PATCH", self._pages_path(f"/{page_id}"), json=body)

    def delete_page(self, page_id: str) -> dict[str, Any]:
        return self._request("DELETE", self._pages_path(f"/{page_id}"))

    def move_page(
        self,
        page_id: str,
        destination_path: str,
        destination_locale: str = "en",
        update_links: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"path": destination_path, "locale": destination_locale}
        if update_links:
            body["updateLinks"] = True
        return self._request("PUT", self._pages_path(f"/{page_id}/path"), json=body)

    # ------------------------------------------------------------------
    # Versions, recycle bin, tags
    # ------------------------------------------------------------------

    def list_versions(self, page_id: str) -> list[dict[str, Any]]:
        """The page's version history, newest first."""
        data = self._request("GET", self._pages_path(f"/{page_id}/history"))
        entries: list[dict[str, Any]] = data if isinstance(data, list) else []
        return sorted(entries, key=lambda e: e.get("versionDate") or "", reverse=True)

    def get_version(self, page_id: str, version_id: str) -> dict[str, Any] | None:
        response = self._send("GET", self._pages_path(f"/{page_id}/history/{version_id}"))
        if response.status_code == 404:
            return None
        return self._truncate_content(self._json(response), version=True)

    def list_deleted(self, locale: str) -> list[dict[str, Any]]:
        data = self._request("GET", self._pages_path("/deleted"), params={"locale": locale})
        return data if isinstance(data, list) else []

    def restore_page(
        self,
        page_id: str,
        version_id: str,
        *,
        path: str | None = None,
        locale: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Bring a deleted page back from the recycle bin (optionally under a new path)."""
        body: dict[str, Any] = {"versionId": version_id}
        if path is not None:
            body["path"] = path
        if locale is not None:
            body["locale"] = locale
        if title is not None:
            body["title"] = title
        return self._request("POST", self._pages_path(f"/{page_id}/restore"), json=body)

    def render_page(self, page_id: str) -> dict[str, Any]:
        """Queue the page to be rendered again from its source.

        Wiki.js serves the stored render, and a REST write does not refresh it, so
        readers and full-text search keep the old page until this runs.
        """
        return self._request("POST", self._pages_path(f"/{page_id}/render"))

    def list_tags(self) -> list[dict[str, Any]]:
        data = self._request("GET", f"/sites/{self.site_id}/tags")
        return data if isinstance(data, list) else []

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _publish_state(is_published: bool) -> str:
        return "published" if is_published else "draft"

    @staticmethod
    def _normalize(page: dict[str, Any]) -> dict[str, Any]:
        """Add the v2-style `isPublished` flag derived from v3's `publishState`."""
        state = page.get("publishState")
        if state is not None:
            page["isPublished"] = state == "published"
        return page

    def _page_from_response(
        self, response: httpx.Response, *, full: bool = False
    ) -> dict[str, Any] | None:
        if response.status_code == 404:
            return None
        page = self._normalize(self._json(response))
        return page if full else self._truncate_content(page)

    @staticmethod
    def _truncate_content(
        page: dict[str, Any] | None, *, version: bool = False
    ) -> dict[str, Any] | None:
        """Cut content over CHARACTER_LIMIT, flag it, and append the marker notice.

        The notice carries TRUNCATION_MARKER so a write of this text is refused
        (validate_content), and the page gains `truncated`/`originalLength` so a
        caller can tell a short page from a cut one. For a page the notice names
        the exact path and locale of the full read (DE and EN pages often share a
        path, so a bare `path=...` could fetch the wrong language). For a page
        version a full read of the page would return the CURRENT page, not that
        version, so the notice says it can only be restored from the Wiki.js UI.
        """
        if page and page.get("content") and len(page["content"]) > CHARACTER_LIMIT:
            original_length = len(page["content"])
            head = (
                f"\n\n{TRUNCATION_MARKER} Content truncated after {CHARACTER_LIMIT} of "
                f"{original_length} chars. "
            )
            if version:
                tail = (
                    "This is a truncated read of a page version and cannot be written back or "
                    "rolled back through the tools; restore it from the Wiki.js UI."
                )
            else:
                path = page.get("path") or "<path>"
                locale = page.get("locale") or "<locale>"
                tail = (
                    "Re-read the whole page with "
                    f'wikijs_get_page(full=true, path="{path}", locale="{locale}") before '
                    "editing; do NOT write this truncated text back, it would overwrite the "
                    "rest of the page."
                )
            page["content"] = page["content"][:CHARACTER_LIMIT] + head + tail
            page["truncated"] = True
            page["originalLength"] = original_length
        return page
