"""Tests for tools/pages.py — business logic behind the wikijs_* MCP tools.

Wiki.js 3 updates are partial (PATCH): update_page sends only the fields the
caller passed, so there is no auto-fetch of title/description/tags any more.
The one remaining fetch is for the content-shrink guard and path resolution.
"""
from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock

import httpx
import pytest
from tools import history, pages
from tools.client import WikiJsClient, WikiJsError
from tools.validation import CHARACTER_LIMIT, TRUNCATION_MARKER

PID = "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a"
NEW_PID = "7c1f2a9e-5b34-4c0a-9d41-0e6a8b2f3d10"
MISSING_PID = "00000000-0000-4000-8000-000000000000"
SITE_ID = "40a75b1e-4ef8-44fe-9d65-92d7b0e243df"


def make_client(**overrides) -> MagicMock:
    client = MagicMock()
    client.get_page_by_id.return_value = {
        "id": PID,
        "path": "test/page",
        "title": "Test Page",
        "content": "# Existing Content\n\nThis is the existing content.",
        "locale": "en",
        "isPublished": False,
        "tags": ["existing-tag"],
    }
    client.get_page_by_path.return_value = {
        "id": PID,
        "path": "test/page",
        "title": "Test Page",
        "content": "# Existing Content\n\nThis is the existing content.",
        "locale": "en",
        "isPublished": False,
        "tags": ["existing-tag"],
    }
    client.update_page.return_value = {"ok": True, "message": "Page updated successfully"}
    client.active_locales.return_value = ["en", "de-DE"]
    for key, value in overrides.items():
        setattr(client, key, value)
    return client


class TestUpdatePagePartial:
    def test_metadata_only_update_sends_only_that_field_and_fetches_nothing(self):
        client = make_client()
        pages.update_page(client, page_id=PID, is_published=True)

        client.get_page_by_id.assert_not_called()
        client.update_page.assert_called_with(
            page_id=PID,
            content=None,
            title=None,
            description=None,
            is_published=True,
            tags=None,
            reason=None,
            locale_relations=None,
        )

    def test_title_only_update(self):
        client = make_client()
        pages.update_page(client, page_id=PID, title="New Title")
        args = client.update_page.call_args.kwargs
        assert args["title"] == "New Title"
        assert args["content"] is None

    def test_description_only_update(self):
        client = make_client()
        pages.update_page(client, page_id=PID, description="New description")
        args = client.update_page.call_args.kwargs
        assert args["description"] == "New description"
        assert args["content"] is None

    def test_explicit_content_is_sent_unchanged(self):
        client = make_client()
        pages.update_page(client, page_id=PID, content="# New Content", is_published=True)
        args = client.update_page.call_args.kwargs
        assert args["content"] == "# New Content"
        assert args["is_published"] is True

    def test_resolves_page_by_path_and_uses_its_id(self):
        client = make_client()
        pages.update_page(client, path="test/page", locale="en", is_published=True)

        client.get_page_by_path.assert_called_with("test/page", "en")
        args = client.update_page.call_args.kwargs
        assert args["page_id"] == PID
        assert args["content"] is None

    def test_tags_are_passed_through_when_set(self):
        client = make_client()
        pages.update_page(client, page_id=PID, content="# Updated Content", tags=["new-tag"])
        assert client.update_page.call_args.kwargs["tags"] == ["new-tag"]

    def test_tags_are_left_alone_when_omitted(self):
        client = make_client()
        pages.update_page(client, page_id=PID, content="# Updated Content")
        assert client.update_page.call_args.kwargs["tags"] is None


class TestUpdatePageContentShrinkGuard:
    """Safety net against wikijs_update_page's `content` silently wiping a
    page — content has no diff/merge, it fully REPLACES the body. Regression
    coverage for the incident that motivated this guard: a caller passed an
    unexpanded placeholder as `content`, which wiped a real multi-KB page
    with zero error or warning."""

    _OLD_CONTENT = "# Existing\n\n" + ("Lorem ipsum dolor sit amet. " * 20)  # well over 200 chars

    def _client_with_old_content(self) -> MagicMock:
        return make_client(
            get_page_by_id=MagicMock(
                return_value={
                    "id": PID,
                    "path": "test/page",
                    "title": "Test Page",
                    "content": self._OLD_CONTENT,
                    "locale": "en",
                    "isPublished": False,
                    "tags": [],
                }
            )
        )

    def test_blocks_drastic_shrink_without_confirmation(self):
        client = self._client_with_old_content()
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, page_id=PID, content="short")
        client.update_page.assert_not_called()

    def test_error_names_old_and_new_lengths_and_the_escape_hatch(self):
        client = self._client_with_old_content()
        with pytest.raises(ValueError) as exc_info:
            pages.update_page(client, page_id=PID, content="short")
        message = str(exc_info.value)
        assert str(len(self._OLD_CONTENT)) in message
        # Must be the MCP-facing camelCase name (server.py's actual parameter),
        # not the internal Python kwarg — this text is what an LLM caller sees
        # and retries with.
        assert "confirmContentShrink" in message
        assert "confirm_content_shrink" not in message

    def test_allows_drastic_shrink_with_confirmation(self):
        client = self._client_with_old_content()
        pages.update_page(client, page_id=PID, content="short", confirm_content_shrink=True)
        assert client.update_page.call_args.kwargs["content"] == "short"

    def test_allows_similar_size_replacement_without_confirmation(self):
        client = self._client_with_old_content()
        new_content = self._OLD_CONTENT + " Plus a bit more text appended."
        pages.update_page(client, page_id=PID, content=new_content)
        assert client.update_page.call_args.kwargs["content"] == new_content

    def test_skips_guard_for_small_existing_pages(self):
        """Default fixture content (~51 chars) is under the guard's minimum length."""
        client = make_client()
        pages.update_page(client, page_id=PID, content="x")
        assert client.update_page.call_args.kwargs["content"] == "x"

    def test_does_not_apply_when_content_is_omitted(self):
        """Metadata-only updates never touch content, so the guard must not fire."""
        client = self._client_with_old_content()
        pages.update_page(client, page_id=PID, is_published=True)
        client.get_page_by_id.assert_not_called()
        assert client.update_page.call_args.kwargs["content"] is None

    def test_blocks_drastic_shrink_when_page_resolved_by_path(self):
        """current_page comes from get_page_by_path on this branch, not
        get_page_by_id — a distinct code path that must be guarded too."""
        client = make_client(
            get_page_by_path=MagicMock(
                return_value={
                    "id": PID,
                    "path": "test/page",
                    "title": "Test Page",
                    "content": self._OLD_CONTENT,
                    "locale": "en",
                    "isPublished": False,
                    "tags": [],
                }
            )
        )
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, path="test/page", locale="en", content="short")
        client.update_page.assert_not_called()


class TestUpdatePageErrors:
    def test_raises_when_page_not_found_by_id(self):
        client = make_client(get_page_by_id=MagicMock(return_value=None))
        with pytest.raises(ValueError, match="not found"):
            pages.update_page(client, page_id=MISSING_PID, content="# New")

    def test_raises_when_page_not_found_by_path(self):
        client = make_client(get_page_by_path=MagicMock(return_value=None))
        with pytest.raises(ValueError, match="not found"):
            pages.update_page(client, path="nonexistent/page", is_published=True)

    def test_raises_when_neither_id_nor_path_provided(self):
        client = make_client()
        with pytest.raises(ValueError, match="id.*path|path.*id"):
            pages.update_page(client, is_published=True)


class TestCreatePage:
    def test_creates_page_successfully(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        result = pages.create_page(
            client, path="new/page", title="New", content="content", description="desc"
        )
        assert result["page"]["id"] == NEW_PID
        assert "new/page" in result["message"]

    def test_rejects_invalid_editor(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.create_page(
                client, path="p", title="T", content="c", description="d", editor="Word Perfect"
            )


class TestGetPage:
    def test_returns_page_by_id(self):
        client = make_client()
        result = pages.get_page(client, page_id=PID)
        assert result["id"] == PID

    def test_raises_when_neither_id_nor_path(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.get_page(client)

    def test_raises_when_page_not_found(self):
        client = make_client(get_page_by_id=MagicMock(return_value=None))
        with pytest.raises(ValueError, match="not found"):
            pages.get_page(client, page_id=PID)


def only_in(*locales: str) -> dict[str, MagicMock]:
    """get_page_by_path and page_exists for a wiki whose page exists only under `locales`."""
    page = {"id": PID, "path": "osticket/api-endpoints", "title": "API", "content": "x"}

    def _lookup(path, locale, **_kwargs):
        return {**page, "locale": locale} if locale in locales else None

    return {
        "get_page_by_path": MagicMock(side_effect=_lookup),
        "page_exists": MagicMock(side_effect=lambda path, locale: locale in locales),
    }


class TestLocaleHintOnMiss:
    """#59: a miss under a locale the wiki does not have ("de" next to "de-DE")
    must not read like a missing page."""

    def test_get_page_with_inactive_locale_points_to_the_existing_locale(self):
        client = make_client(**only_in("de-DE", "en"))
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        message = str(exc.value)
        assert 'locale "de"' in message
        assert "not an active locale" in message
        assert '"de-DE"' in message
        assert "exists" in message

    def test_the_probe_downloads_no_content(self):
        client = make_client(**only_in("de-DE"))
        with pytest.raises(ValueError):
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        assert client.page_exists.call_count == 2
        # Only the caller's own lookup reads a page body.
        assert client.get_page_by_path.call_count == 1

    def test_miss_under_an_active_locale_stays_a_plain_miss(self):
        client = make_client(**only_in("en"))
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de-DE")
        message = str(exc.value)
        assert "Page not found at path: osticket/api-endpoints" in message
        assert "not an active locale" not in message
        client.page_exists.assert_not_called()

    def test_failing_locale_lookup_keeps_the_plain_miss(self):
        client = make_client(**only_in("de-DE"))
        client.active_locales.side_effect = WikiJsError("bootstrap down")
        with pytest.raises(ValueError, match="Page not found at path: osticket/api-endpoints"):
            pages.get_page(client, path="osticket/api-endpoints", locale="de")

    def test_wiki_without_locale_list_keeps_the_plain_miss(self):
        client = make_client(**only_in("de-DE"))
        client.active_locales.return_value = []
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        assert "not an active locale" not in str(exc.value)

    def test_failing_probe_still_names_the_active_locales(self):
        client = make_client(**only_in("de-DE"))
        client.page_exists.side_effect = WikiJsError("timeout")
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        message = str(exc.value)
        assert "not an active locale" in message
        assert '"de-DE"' in message
        assert "exists" not in message

    def test_page_in_no_active_locale_says_so(self):
        client = make_client(**only_in())
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        message = str(exc.value)
        assert "not an active locale" in message
        assert "exists in" not in message

    def test_page_in_several_locales_asks_for_one_of_them(self):
        client = make_client(**only_in("de-DE", "en"))
        with pytest.raises(ValueError, match="one of these locales"):
            pages.get_page(client, path="osticket/api-endpoints", locale="de")

    def test_lookup_by_path_in_other_tools_gives_the_hint(self):
        client = make_client(**only_in("de-DE"))
        with pytest.raises(ValueError, match="not an active locale"):
            pages.delete_page(client, path="osticket/api-endpoints", locale="de")
        client.delete_page.assert_not_called()

    def test_update_by_path_gives_the_hint(self):
        client = make_client(**only_in("de-DE"))
        with pytest.raises(ValueError, match="not an active locale"):
            pages.update_page(client, path="osticket/api-endpoints", locale="de", content="# New")
        client.update_page.assert_not_called()

    def test_probes_are_capped(self):
        client = make_client(**only_in())
        client.active_locales.return_value = [f"x{i}" for i in range(50)]
        with pytest.raises(ValueError, match="not an active locale"):
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        assert client.page_exists.call_count == pages._MAX_PROBED_LOCALES

    def test_with_a_real_client_against_a_wiki_that_has_only_de_de(self):
        """The case of the issue end to end: HTTP 404 for "de", bootstrap names "de-DE"."""
        import json

        from tools.client import path_hash

        route = f"/_api/sites/{SITE_ID}/pages/{path_hash('osticket/api-endpoints')}"
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path == "/_api/bootstrap":
                return httpx.Response(
                    200, json={"site": {"id": SITE_ID, "locales": {"primary": "en", "active": ["de-DE"]}}}
                )
            if request.url.path == route:
                if request.url.params["locale"] == "de-DE":
                    return httpx.Response(
                        200,
                        json={"id": PID, "path": "osticket/api-endpoints", "title": "API", "locale": "de-DE"},
                    )
                return httpx.Response(404, json={"ok": False, "message": "This page does not exist."})
            return httpx.Response(500, content=json.dumps({"message": request.url.path}))

        client = WikiJsClient(
            "https://wiki.example.com", "t", transport=httpx.MockTransport(handler), sleep=lambda _s: None
        )
        with pytest.raises(ValueError) as exc:
            pages.get_page(client, path="osticket/api-endpoints", locale="de")
        message = str(exc.value)
        assert 'not an active locale of this wiki (active: "de-DE")' in message
        assert 'The page exists in: "de-DE"' in message
        assert len([c for c in calls if c.url.path == "/_api/bootstrap"]) == 1
        assert pages.get_page(client, path="osticket/api-endpoints", locale="de-DE")["locale"] == "de-DE"


class TestEmptyListingUnderInactiveLocale:
    """#59: an empty list for a locale the wiki does not have reads like "nothing there"."""

    def test_list_pages_warns(self):
        client = make_client()
        client.list_pages.return_value = {"pages": [], "total": 0}
        result = pages.list_pages(client, locale="de")
        assert "not an active locale" in result["warning"]
        assert '"de-DE"' in result["warning"]

    def test_search_pages_warns(self):
        client = make_client()
        client.search_pages.return_value = {"results": [], "suggestions": [], "totalHits": 0}
        assert "not an active locale" in pages.search_pages(client, query="api", locale="de")["warning"]

    def test_list_deleted_pages_warns(self):
        client = make_client()
        client.list_deleted.return_value = []
        assert "not an active locale" in pages.list_deleted_pages(client, locale="de")["warning"]

    def test_listing_with_entries_under_an_inactive_locale_has_no_warning_and_asks_nothing(self):
        """The locale may have been switched off after its pages were written."""
        client = make_client()
        page = {"id": PID, "path": "a", "title": "A", "locale": "de"}
        client.list_pages.return_value = {"pages": [page], "total": 1}
        client.search_pages.return_value = {"results": [page], "suggestions": [], "totalHits": 1}
        client.list_deleted.return_value = [{"pageId": PID, "versionId": "v", "locale": "de"}]
        assert "warning" not in pages.list_pages(client, locale="de")
        assert "warning" not in pages.search_pages(client, query="api", locale="de")
        assert "warning" not in pages.list_deleted_pages(client, locale="de")
        client.active_locales.assert_not_called()

    def test_empty_listing_under_an_active_locale_has_no_warning(self):
        client = make_client()
        client.list_pages.return_value = {"pages": [], "total": 0}
        assert "warning" not in pages.list_pages(client, locale="en")

    def test_listing_without_a_locale_filter_has_no_warning_and_asks_nothing(self):
        client = make_client()
        client.list_pages.return_value = {"pages": [], "total": 0}
        assert "warning" not in pages.list_pages(client)
        client.active_locales.assert_not_called()

    def test_failing_locale_lookup_leaves_the_empty_listing_as_it_is(self):
        client = make_client()
        client.list_pages.return_value = {"pages": [], "total": 0}
        client.active_locales.side_effect = WikiJsError("down")
        assert "warning" not in pages.list_pages(client, locale="de")


class TestListPages:
    def test_maps_pagination(self):
        client = make_client()
        client.list_pages.return_value = {
            "pages": [
                {"id": 1, "path": "a", "title": "A", "locale": "en", "tags": []},
            ],
            "total": 5,
        }
        result = pages.list_pages(client, limit=1, offset=0)
        assert result["pagination"]["has_more"] is True
        assert result["pagination"]["next_offset"] == 1

    def test_the_publish_state_is_looked_up_unless_the_caller_skips_it(self):
        client = make_client()
        client.list_pages.return_value = {"pages": [], "total": 0}
        pages.list_pages(client, limit=1)
        assert client.list_pages.call_args.kwargs.get("publish_state", True) is True
        pages.list_pages(client, limit=1, publish_state=False)
        assert client.list_pages.call_args.kwargs["publish_state"] is False

    def test_rejects_out_of_range_limit(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.list_pages(client, limit=0)


class TestSearchPages:
    def test_rejects_short_query(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.search_pages(client, query="a")


class TestDeletePage:
    def test_resolves_id_from_path(self):
        client = make_client()
        client.delete_page.return_value = {"succeeded": True, "errorCode": 0, "message": "ok"}
        pages.delete_page(client, path="test/page", locale="en")
        client.delete_page.assert_called_with(PID)

    def test_raises_when_neither_id_nor_path(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.delete_page(client)


class TestMovePage:
    def test_moves_by_id(self):
        client = make_client()
        client.move_page.return_value = {"succeeded": True, "errorCode": 0, "message": "ok"}
        result = pages.move_page(client, page_id=PID, destination_path="new/path")
        assert result["to"] == "new/path"
        client.move_page.assert_called_with(PID, "new/path", "en", update_links=False)

    def test_raises_when_neither_id_nor_path(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.move_page(client, destination_path="new/path")


class TestCreatePageSourceTracking:
    """Phase 2: optional source_repo/source_ref/summary logged to page_history, never in content."""

    def test_logs_history_when_source_ref_given(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        pages.create_page(
            client, path="new/page", title="New", content="content", description="desc",
            locale="de-DE", source_repo="wikijs-plugin", source_ref="abc123", summary="Initial docs",
        )
        entries = history.get_page_history("new/page")
        assert len(entries) == 1
        assert entries[0]["source_ref"] == "abc123"
        assert entries[0]["source_repo"] == "wikijs-plugin"
        assert entries[0]["summary"] == "Initial docs"
        assert entries[0]["locale"] == "de-DE"

    def test_no_history_row_when_no_source_fields_given(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        pages.create_page(client, path="new/page", title="New", content="content", description="desc")
        assert history.get_page_history("new/page") == []

    def test_source_fields_never_reach_the_wikijs_client(self):
        """The visible page content/description must never carry the source ref."""
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        pages.create_page(
            client, path="new/page", title="New", content="content", description="desc",
            source_ref="abc123",
        )
        call_kwargs = client.create_page.call_args.kwargs
        assert "abc123" not in call_kwargs["content"]
        assert "abc123" not in call_kwargs["description"]
        assert "source_ref" not in call_kwargs

    def test_history_logging_failure_does_not_fail_an_already_successful_write(self, monkeypatch, capsys):
        """Regression test: the Wiki.js write already committed by the time
        history logging runs — a DB error there must degrade to a stderr
        message, never propagate and make a successful create look failed."""
        def _raise(*a, **kw):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(history, "log_page_change", _raise)
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        result = pages.create_page(
            client, path="new/page", title="New", content="content", description="desc",
            source_ref="abc123",
        )
        assert result["page"]["id"] == NEW_PID
        assert "page-history logging failed" in capsys.readouterr().err


class TestUpdatePageSourceTracking:
    def test_logs_history_using_explicit_path(self):
        client = make_client()
        pages.update_page(
            client, path="test/page", locale="en", content="# Updated",
            source_repo="wikijs-plugin", source_ref="def456",
        )
        entries = history.get_page_history("test/page")
        assert len(entries) == 1
        assert entries[0]["source_ref"] == "def456"

    def test_logs_history_using_id_by_resolving_path(self):
        """No path given directly — must resolve it (from the auto-fetched current page) before logging."""
        client = make_client()
        pages.update_page(client, page_id=PID, is_published=True, source_ref="ghi789")
        entries = history.get_page_history("test/page")  # make_client()'s fixture page path
        assert len(entries) == 1
        assert entries[0]["source_ref"] == "ghi789"

    def test_no_history_row_when_no_source_fields_given(self):
        client = make_client()
        pages.update_page(client, page_id=PID, is_published=True)
        assert history.get_page_history("test/page") == []

    def test_logs_actual_page_locale_not_request_default_when_resolving_by_id(self):
        """Regression test: an ID-based update must log the page's real locale
        (from the auto-fetched current page), not silently default to "en"
        just because the caller's `locale` kwarg defaulted to "en"."""
        client = make_client(
            get_page_by_id=MagicMock(return_value={
                "id": PID, "path": "test/page", "title": "Test Page",
                "content": "c", "locale": "de", "isPublished": False, "tags": [],
            })
        )
        pages.update_page(client, page_id=PID, is_published=True, source_ref="abc123")
        de_entries = history.get_page_history("test/page", locale="de")
        en_entries = history.get_page_history("test/page", locale="en")
        assert [e["source_ref"] for e in de_entries] == ["abc123"]
        assert en_entries == []

    def test_history_logging_failure_does_not_fail_an_already_successful_write(self, monkeypatch, capsys):
        def _raise(*a, **kw):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(history, "log_page_change", _raise)
        client = make_client()
        result = pages.update_page(
            client, path="test/page", locale="en", content="# Updated", source_ref="def456",
        )
        assert "updated successfully" in result["message"]
        assert "page-history logging failed" in capsys.readouterr().err

    def test_logs_history_via_fallback_fetch_when_full_payload_given_by_id(self):
        """page_id + explicit content/title/description still triggers
        update_page's auto-fetch (needed for the content-shrink guard), which
        populates current_page/path for _log_update_history_safely. This test
        guards the outcome (history gets logged) regardless of which fetch
        path supplies the page — it would also catch a regression back to
        the old "auto-fetch skipped when everything is given" behavior,
        which relied on _log_update_history_safely's own separate
        client.get_page_by_id() fallback to learn the path/locale."""
        client = make_client()
        pages.update_page(
            client, page_id=PID, content="# New", title="New Title", description="New desc",
            source_ref="jkl012",
        )
        entries = history.get_page_history("test/page")
        assert [e["source_ref"] for e in entries] == ["jkl012"]


class TestGetPageHistoryTool:
    def test_returns_logged_entries_for_path(self):
        history.log_page_change(page_path="mcp/wikijs-plugin", locale="de", source_ref="abc123")
        result = pages.get_page_history(path="mcp/wikijs-plugin")
        assert result["path"] == "mcp/wikijs-plugin"
        assert len(result["entries"]) == 1
        assert result["entries"][0]["source_ref"] == "abc123"

    def test_rejects_out_of_range_limit(self):
        with pytest.raises(ValueError):
            pages.get_page_history(path="mcp/wikijs-plugin", limit=0)

    def test_empty_for_unknown_path(self):
        result = pages.get_page_history(path="no/such/page")
        assert result["entries"] == []

    def test_accepts_paths_that_validate_path_would_reject(self):
        """Regression test: a page created/discovered outside this tool can
        have a path with a dot or non-ASCII char (validate_path's charset
        restriction is for writes, not for looking up an existing log
        entry). Logged verbatim via log_page_change to mirror how
        _log_update_history_safely writes whatever Wiki.js returns."""
        history.log_page_change(page_path="docs/v1.2", locale="en", source_ref="abc123")
        result = pages.get_page_history(path="docs/v1.2")
        assert [e["source_ref"] for e in result["entries"]] == ["abc123"]


class TestReasonForChange:
    def test_create_passes_summary_as_reason(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        pages.create_page(client, path="new/page", title="New", content="c", description="d", summary="Initial docs")
        assert client.create_page.call_args.kwargs["reason"] == "Initial docs"

    def test_update_passes_summary_as_reason(self):
        client = make_client()
        pages.update_page(client, page_id=PID, title="T", summary="Fix typo")
        assert client.update_page.call_args.kwargs["reason"] == "Fix typo"

    def test_reason_is_capped_at_wiki_limit(self):
        client = make_client()
        pages.update_page(client, page_id=PID, title="T", summary="x" * 400)
        assert len(client.update_page.call_args.kwargs["reason"]) == 255

    def test_empty_summary_sends_no_reason(self):
        client = make_client()
        pages.update_page(client, page_id=PID, title="T")
        assert client.update_page.call_args.kwargs["reason"] is None


class TestMoveUpdateLinks:
    def test_update_links_is_passed_through(self):
        client = make_client()
        pages.move_page(client, page_id=PID, destination_path="new/path", update_links=True)
        client.move_page.assert_called_with(PID, "new/path", "en", update_links=True)

    def test_update_links_defaults_to_false(self):
        client = make_client()
        pages.move_page(client, page_id=PID, destination_path="new/path")
        client.move_page.assert_called_with(PID, "new/path", "en", update_links=False)


class TestVersionTools:
    def _versions(self, n=3):
        return [{"id": f"v{i}", "action": "updated", "versionDate": f"2026-11-0{i}T10:00:00.000Z",
                 "changedFields": ["content"], "reason": "r", "path": "test/page", "title": "T",
                 "author": {"id": "u", "name": "Admin", "email": "a@b"}, "via": None}
                for i in range(n, 0, -1)]

    def test_list_versions_by_id_limits_and_trims_fields(self):
        client = make_client()
        client.list_versions.return_value = self._versions(3)
        result = pages.list_page_versions(client, page_id=PID, limit=2)
        client.list_versions.assert_called_with(PID)
        assert [v["id"] for v in result["versions"]] == ["v3", "v2"]
        assert result["total"] == 3
        assert result["versions"][0]["author"] == "Admin"
        assert "email" not in str(result)

    def test_list_versions_by_path_resolves_id(self):
        client = make_client()
        client.list_versions.return_value = self._versions(1)
        pages.list_page_versions(client, path="test/page", locale="en")
        client.get_page_by_path.assert_called_with("test/page", "en")
        client.list_versions.assert_called_with(PID)

    def test_list_versions_requires_id_or_path(self):
        with pytest.raises(ValueError, match="id.*path|path.*id"):
            pages.list_page_versions(make_client())

    def test_get_version_returns_content(self):
        client = make_client()
        client.get_version.return_value = {"id": "v1", "content": "# Old", "action": "updated",
                                           "versionDate": "d", "reason": "", "path": "p", "title": "T",
                                           "author": {"name": "Admin"}, "meta": {"tags": ["a"]}}
        result = pages.get_page_version(client, page_id=PID, version_id="v1")
        assert result["content"] == "# Old"
        assert result["tags"] == ["a"]

    def test_get_version_not_found(self):
        client = make_client()
        client.get_version.return_value = None
        with pytest.raises(ValueError, match="not found"):
            pages.get_page_version(client, page_id=PID, version_id="nope")

    def test_version_id_is_validated(self):
        with pytest.raises(ValueError):
            pages.get_page_version(make_client(), page_id=PID, version_id="../x")


class TestRecycleBinTools:
    def test_list_deleted(self):
        client = make_client()
        client.list_deleted.return_value = [
            {"pageId": PID, "versionId": "v9", "path": "a", "title": "A", "locale": "en",
             "deletedAt": "2026-11-13T15:30:00Z", "deletedBy": {"id": "u", "name": "Admin"}, "editor": "markdown"},
        ]
        result = pages.list_deleted_pages(client, locale="en")
        client.list_deleted.assert_called_with("en")
        assert result["pages"][0] == {
            "pageId": PID, "versionId": "v9", "path": "a", "title": "A", "locale": "en",
            "deletedAt": "2026-11-13T15:30:00Z", "deletedBy": "Admin",
        }

    def test_restore_page(self):
        client = make_client()
        client.restore_page.return_value = {"ok": True, "page": {"id": PID, "path": "a", "title": "A"}}
        result = pages.restore_page(client, page_id=PID, version_id="v9")
        client.restore_page.assert_called_with(PID, "v9", path=None, locale=None, title=None)
        assert result["page"]["id"] == PID

    def test_restore_validates_destination_path(self):
        with pytest.raises(ValueError):
            pages.restore_page(make_client(), page_id=PID, version_id="v9", path="../bad")

    def test_delete_message_mentions_recycle_bin(self):
        client = make_client()
        client.delete_page.return_value = {"ok": True}
        result = pages.delete_page(client, page_id=PID)
        assert "recycle bin" in result["message"]


class TestListTags:
    def test_returns_tags_sorted_by_usage(self):
        client = make_client()
        client.list_tags.return_value = [{"tag": "b", "usageCount": 2}, {"tag": "a", "usageCount": 9}]
        result = pages.list_tags(client)
        assert [t["tag"] for t in result["tags"]] == ["a", "b"]


class TestLocaleRelationsTools:
    rel = [{"locale": "en", "path": "mcp/x"}]

    def test_create_passes_relations(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "mcp/x", "title": "T"}
        pages.create_page(client, path="mcp/x", title="T", content="c", description="d",
                          locale="de-DE", locale_relations=self.rel)
        assert client.create_page.call_args.kwargs["locale_relations"] == self.rel

    def test_create_without_relations_passes_none(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "p", "title": "T"}
        pages.create_page(client, path="p", title="T", content="c", description="d")
        assert client.create_page.call_args.kwargs["locale_relations"] is None

    def test_update_passes_relations_without_fetching(self):
        client = make_client()
        pages.update_page(client, page_id=PID, locale_relations=self.rel)
        client.get_page_by_id.assert_not_called()
        assert client.update_page.call_args.kwargs["locale_relations"] == self.rel

    def test_empty_list_unlinks(self):
        client = make_client()
        pages.update_page(client, page_id=PID, locale_relations=[])
        assert client.update_page.call_args.kwargs["locale_relations"] == []

    @pytest.mark.parametrize("bad", [
        [{"locale": "EN", "path": "a"}],
        [{"locale": "en", "path": "../a"}],
        [{"locale": "en"}],
        [{"locale": "en", "path": "a", "extra": "x"}],
        ["en"],
        [{"locale": "en", "path": "a"}] * 11,
    ])
    def test_invalid_relations_are_rejected(self, bad):
        client = make_client()
        with pytest.raises(ValueError):
            pages.update_page(client, page_id=PID, locale_relations=bad)
        client.update_page.assert_not_called()

    def test_get_page_returns_relations_and_publish_state(self):
        client = make_client(get_page_by_id=MagicMock(return_value={
            "id": PID, "path": "p", "title": "T", "locale": "en", "publishState": "draft",
            "isPublished": False, "localeRelations": [{"locale": "de-DE", "path": "p", "title": "T"}],
        }))
        result = pages.get_page(client, page_id=PID)
        assert result["localeRelations"] == [{"locale": "de-DE", "path": "p", "title": "T"}]
        assert result["publishState"] == "draft"


class TestRenderAfterWrite:
    """Wiki.js shows the stored render, not the source. A REST write does not refresh it:
    without a queued render readers (and search) keep the old page. Found live."""

    def test_update_with_content_queues_a_render(self):
        client = make_client()
        result = pages.update_page(client, page_id=PID, content="# New")
        client.render_page.assert_called_once_with(PID)
        assert result["renderQueued"] is True

    def test_update_without_content_does_not_render(self):
        client = make_client()
        result = pages.update_page(client, page_id=PID, title="T")
        client.render_page.assert_not_called()
        assert "renderQueued" not in result

    def test_update_by_path_renders_the_resolved_id(self):
        client = make_client()
        pages.update_page(client, path="test/page", locale="en", content="# New")
        client.render_page.assert_called_once_with(PID)

    def test_create_queues_a_render(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "p", "title": "T"}
        result = pages.create_page(client, path="p", title="T", content="c", description="d")
        client.render_page.assert_called_once_with(NEW_PID)
        assert result["renderQueued"] is True

    def test_render_failure_does_not_fail_the_write(self):
        from tools.client import WikiJsError
        client = make_client()
        client.render_page.side_effect = WikiJsError("Wiki.js API error (HTTP 429): slow down")
        result = pages.update_page(client, page_id=PID, content="# New")
        assert result["renderQueued"] is False
        assert "429" in result["renderWarning"]
        assert "wikijs_render_page" in result["renderWarning"]

    def test_render_page_tool_by_path(self):
        client = make_client()
        client.render_page.return_value = {"ok": True, "message": "Page queued for rendering."}
        result = pages.render_page(client, path="test/page", locale="en")
        client.render_page.assert_called_once_with(PID)
        assert result["pageId"] == PID


BIG_PAGE = {
    "id": PID, "path": "test/page", "title": "T", "locale": "en", "publishState": "draft",
    "updatedAt": "2026-11-13T16:44:40.072Z", "render": "<p>" + "x" * 5000 + "</p>",
    "toc": [{"key": "a"}], "authorId": "u", "navigationId": "n", "scriptJsLoad": "",
}


class TestCompactResults:
    """The Wiki.js response carries the whole page (render, toc, ...). Echoing it back
    to the model wastes context, so write results carry a short summary only."""

    def test_update_result_is_compact(self):
        client = make_client()
        client.update_page.return_value = {"ok": True, "message": "Page updated successfully.", "page": BIG_PAGE}
        result = pages.update_page(client, page_id=PID, title="T")
        assert result["result"]["page"] == {
            "id": PID, "path": "test/page", "title": "T", "locale": "en",
            "publishState": "draft", "updatedAt": "2026-11-13T16:44:40.072Z",
        }
        assert "render" not in str(result)

    def test_move_result_is_compact(self):
        client = make_client()
        client.move_page.return_value = {"ok": True, "message": "moved", "page": BIG_PAGE}
        result = pages.move_page(client, page_id=PID, destination_path="new/path")
        assert result["result"]["page"]["id"] == PID
        assert "render" not in str(result)

    def test_restore_result_is_compact_and_queues_a_render(self):
        client = make_client()
        client.restore_page.return_value = {"ok": True, "page": {**BIG_PAGE, "render": ""}}
        result = pages.restore_page(client, page_id=PID, version_id="v9")
        client.render_page.assert_called_once_with(PID)
        assert result["renderQueued"] is True
        assert result["page"]["id"] == PID
        assert "toc" not in result["page"]

    def test_restore_render_failure_is_a_warning(self):
        from tools.client import WikiJsError
        client = make_client()
        client.restore_page.return_value = {"ok": True, "page": BIG_PAGE}
        client.render_page.side_effect = WikiJsError("Wiki.js API error (HTTP 503): no Puppeteer")
        result = pages.restore_page(client, page_id=PID, version_id="v9")
        assert result["renderQueued"] is False
        assert "wikijs_render_page" in result["renderWarning"]


class TestListTagsFilter:
    TAGS = [{"tag": "sylius", "usageCount": 9}, {"tag": "shopware6", "usageCount": 8},
            {"tag": "sylius-plugin", "usageCount": 2}, {"tag": "oxid", "usageCount": 1}]

    def test_limit_caps_the_result_but_reports_the_total(self):
        client = make_client()
        client.list_tags.return_value = self.TAGS
        result = pages.list_tags(client, limit=2)
        assert [t["tag"] for t in result["tags"]] == ["sylius", "shopware6"]
        assert result["total"] == 4

    def test_query_filters_case_insensitively(self):
        client = make_client()
        client.list_tags.return_value = self.TAGS
        result = pages.list_tags(client, query="SYLIUS")
        assert [t["tag"] for t in result["tags"]] == ["sylius", "sylius-plugin"]
        assert result["total"] == 2

    def test_limit_is_validated(self):
        with pytest.raises(ValueError):
            pages.list_tags(make_client(), limit=0)


class TestUpdatePageLargeContentRoundTrip:
    """#40: a large page read truncated and written back must not store the
    shortened copy over the full page. Two independent defences:
    the marker rejection, and the shrink guard comparing untruncated lengths."""

    def test_writing_back_a_truncated_read_is_rejected(self):
        client = make_client()
        truncated_read = "x" * 100 + f"\n\n{TRUNCATION_MARKER} notice"
        # confirm_content_shrink isolates the marker rejection from the shrink guard.
        with pytest.raises(ValueError, match="truncation marker"):
            pages.update_page(client, page_id=PID, content=truncated_read, confirm_content_shrink=True)
        client.update_page.assert_not_called()

    def test_shrink_guard_compares_against_untruncated_content(self):
        """The exact data-loss scenario: a 400k page, a ~100k rewrite. It must be
        blocked — far less than half the real length — even though a truncated
        read of that page is itself only ~100k."""
        full_page = {
            "id": PID, "path": "test/page", "title": "T",
            "content": "y" * (CHARACTER_LIMIT * 4), "locale": "en",
        }
        client = make_client(get_page_by_id=MagicMock(return_value=full_page))
        new_content = "z" * (CHARACTER_LIMIT - 10)  # ~100k, no marker, < 50% of 400k
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, page_id=PID, content=new_content)
        client.update_page.assert_not_called()

    def test_guard_fetches_untruncated_page(self):
        full_page = {"id": PID, "path": "test/page", "title": "T", "content": "y" * 500, "locale": "en"}
        client = make_client(get_page_by_id=MagicMock(return_value=full_page))
        pages.update_page(client, page_id=PID, content="y" * 480)
        client.get_page_by_id.assert_called_with(PID, full=True)

    def test_guard_fetches_untruncated_page_when_resolved_by_path(self):
        full_page = {"id": PID, "path": "test/page", "title": "T", "content": "y" * 500, "locale": "en"}
        client = make_client(get_page_by_path=MagicMock(return_value=full_page))
        pages.update_page(client, path="test/page", locale="en", content="y" * 480)
        client.get_page_by_path.assert_called_with("test/page", "en", full=True)


class TestLargePageRealClientRoundTrip:
    """End-to-end over a real WikiJsClient + MockTransport (no MagicMock): the
    exact #40 repro — read a 400k page (served cut), change one char, write it
    back — must be refused, and no PATCH must reach Wiki.js."""

    def _client(self, content: str) -> tuple[WikiJsClient, list[httpx.Request]]:
        page = {
            "id": PID, "path": "big/page", "title": "Big", "locale": "en",
            "content": content, "updatedAt": "2026-12-09T10:00:00.000Z",
        }
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.method == "GET" and "/pages/" in request.url.path:
                return httpx.Response(200, json=page)
            if request.method == "PATCH":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404, json={"message": "no route"})

        client = WikiJsClient(
            "https://wiki.example.com", "t",
            transport=httpx.MockTransport(handler), site_id=SITE_ID,
        )
        return client, seen

    @staticmethod
    def _patched(seen: list[httpx.Request]) -> bool:
        return any(r.method == "PATCH" for r in seen)

    def test_reading_then_writing_back_a_large_page_is_refused(self):
        client, seen = self._client("A" * (CHARACTER_LIMIT * 4))

        read = pages.get_page(client, page_id=PID)
        assert read["truncated"] is True
        assert read["originalLength"] == CHARACTER_LIMIT * 4

        edited = read["content"] + "!"  # "change one char", marker still present
        with pytest.raises(ValueError, match="truncation marker"):
            pages.update_page(client, page_id=PID, content=edited, confirm_content_shrink=True)

        assert not self._patched(seen)

    def test_marker_stripped_copy_of_a_huge_page_hits_the_shrink_guard_by_id(self):
        client, seen = self._client("A" * (CHARACTER_LIMIT * 4))
        read = pages.get_page(client, page_id=PID)
        stripped = read["content"].split(TRUNCATION_MARKER)[0]
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, page_id=PID, content=stripped)
        assert not self._patched(seen)

    def test_marker_stripped_copy_of_a_huge_page_hits_the_shrink_guard_by_path(self):
        client, seen = self._client("A" * (CHARACTER_LIMIT * 4))
        read = pages.get_page(client, path="big/page", locale="en")
        stripped = read["content"].split(TRUNCATION_MARKER)[0]
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, path="big/page", locale="en", content=stripped)
        assert not self._patched(seen)

    def test_truncated_copy_of_a_mid_size_page_loses_its_tail_and_is_refused(self):
        """150k page, read cut to 100k, marker dropped: 100k/150k is above the 50 %
        ratio, so only the end-of-page check can catch the lost 50k."""
        body = "".join(f"line {i:06d}\n" for i in range(150_000 // 12 + 1))[:150_000]
        client, seen = self._client(body + "THE-END")
        read = pages.get_page(client, page_id=PID)
        stripped = read["content"].split(TRUNCATION_MARKER)[0]
        assert len(stripped) < CHARACTER_LIMIT + 10
        with pytest.raises(ValueError, match="Refusing update"):
            pages.update_page(client, page_id=PID, content=stripped)
        assert not self._patched(seen)

    def test_a_real_edit_of_a_large_page_with_its_tail_is_allowed(self):
        body = "".join(f"line {i:06d}\n" for i in range(150_000 // 12 + 1))[:150_000]
        client, seen = self._client(body + "THE-END")
        full = pages.get_page(client, path="big/page", locale="en", full=True)
        assert full["truncated"] is False
        edited = full["content"].replace("line 000001\n", "", 1)
        assert len(edited) < len(full["content"])
        pages.update_page(client, page_id=PID, content=edited)
        assert self._patched(seen)

    def test_rewriting_the_ending_of_a_large_page_needs_confirmation(self):
        body = "".join(f"line {i:06d}\n" for i in range(150_000 // 12 + 1))[:150_000]
        client, seen = self._client(body + "THE-END")
        full = pages.get_page(client, path="big/page", locale="en", full=True)
        edited = full["content"].replace("THE-END", "END")
        with pytest.raises(ValueError, match="confirmContentShrink"):
            pages.update_page(client, page_id=PID, content=edited)
        assert not self._patched(seen)

    def test_confirm_content_shrink_lets_a_lost_ending_through(self):
        body = "".join(f"line {i:06d}\n" for i in range(150_000 // 12 + 1))[:150_000]
        client, seen = self._client(body + "THE-END")
        full = pages.get_page(client, path="big/page", locale="en", full=True)
        edited = full["content"].replace("THE-END", "END")
        pages.update_page(client, page_id=PID, content=edited, confirm_content_shrink=True)
        assert self._patched(seen)

    def test_tail_check_covers_the_read_limit_boundary_and_trailing_whitespace(self):
        # exactly at the limit the read is not cut: the check does not apply
        client, seen = self._client("a" * CHARACTER_LIMIT)
        pages.update_page(client, page_id=PID, content="a" * (CHARACTER_LIMIT - 1))
        assert self._patched(seen)
        # one over the limit: a shorter rewrite that lost the ending is refused
        old = "x" * 100 + "y" * (CHARACTER_LIMIT - 99) + "TAIL"
        client, seen = self._client(old + "\n\n")
        with pytest.raises(ValueError, match="confirmContentShrink"):
            pages.update_page(client, page_id=PID, content=old[: len(old) - 60])
        assert not self._patched(seen)
        # trailing newlines of the old page do not count as ending: an intact end passes
        client, seen = self._client(old + "\n\n")
        pages.update_page(client, page_id=PID, content=old[10:] + "\n")
        assert self._patched(seen)

    def test_full_read_by_id_returns_the_whole_page(self):
        client, _ = self._client("A" * (CHARACTER_LIMIT * 2))
        full = pages.get_page(client, page_id=PID, full=True)
        assert len(full["content"]) == CHARACTER_LIMIT * 2
        assert full["truncated"] is False


class TestGetPageTruncationFlags:
    def test_exposes_truncated_and_original_length(self):
        truncated_page = {
            "id": PID, "path": "test/page", "title": "T", "content": "x" * 10 + " notice",
            "truncated": True, "originalLength": 400000, "locale": "en",
        }
        client = make_client(get_page_by_id=MagicMock(return_value=truncated_page))
        result = pages.get_page(client, page_id=PID)
        assert result["truncated"] is True
        assert result["originalLength"] == 400000

    def test_defaults_to_not_truncated_for_a_normal_page(self):
        result = pages.get_page(make_client(), page_id=PID)
        assert result["truncated"] is False
        assert result["originalLength"] is None


class TestGetPageVersionTruncation:
    def test_truncated_version_is_flagged_and_notes_rollback_limit(self):
        version = {
            "id": "v1", "content": "x" * 100 + " notice",
            "truncated": True, "originalLength": 400000, "meta": {},
        }
        client = make_client(get_version=MagicMock(return_value=version))
        result = pages.get_page_version(client, version_id="v1", page_id=PID)
        assert result["truncated"] is True
        assert result["originalLength"] == 400000
        assert "UI" in result["note"]

    def test_normal_version_has_no_note_and_is_not_flagged(self):
        version = {"id": "v1", "content": "short", "meta": {"description": "d"}}
        client = make_client(get_version=MagicMock(return_value=version))
        result = pages.get_page_version(client, version_id="v1", page_id=PID)
        assert result["truncated"] is False
        assert "note" not in result


class TestUpdatePageConcurrentEditGuard:
    """#41: an optional expectedUpdatedAt refuses the update when the page changed
    since it was read, so a concurrent edit is not silently overwritten."""

    _UPDATED_AT = "2026-12-09T10:00:00.000Z"

    def _client(self) -> MagicMock:
        page = {
            "id": PID, "path": "test/page", "title": "T",
            "content": "# Existing content that is long enough for the guard checks here.",
            "locale": "en", "updatedAt": self._UPDATED_AT,
        }
        return make_client(
            get_page_by_id=MagicMock(return_value=page),
            get_page_by_path=MagicMock(return_value=page),
        )

    def test_stale_expected_updated_at_is_rejected(self):
        client = self._client()
        with pytest.raises(ValueError, match="changed since you read it"):
            pages.update_page(
                client, page_id=PID,
                content="# A different body, also long enough to pass the shrink guard here.",
                expected_updated_at="2026-12-01T00:00:00.000Z",
            )
        client.update_page.assert_not_called()

    def test_error_names_the_mcp_parameter(self):
        client = self._client()
        with pytest.raises(ValueError) as exc_info:
            pages.update_page(
                client, page_id=PID,
                content="# A different body, also long enough to pass the shrink guard here.",
                expected_updated_at="2026-12-01T00:00:00.000Z",
            )
        message = str(exc_info.value)
        assert "expectedUpdatedAt" in message
        assert "expected_updated_at" not in message

    def test_matching_expected_updated_at_allows_update(self):
        client = self._client()
        pages.update_page(
            client, page_id=PID,
            content="# A different body, also long enough to pass the shrink guard here.",
            expected_updated_at=self._UPDATED_AT,
        )
        assert client.update_page.called

    def test_guard_also_applies_to_metadata_only_update(self):
        client = self._client()
        with pytest.raises(ValueError, match="changed since you read it"):
            pages.update_page(client, page_id=PID, is_published=True, expected_updated_at="2026-01-01T00:00:00.000Z")
        client.update_page.assert_not_called()

    def test_omitting_parameter_keeps_behaviour_and_fetches_nothing_for_metadata(self):
        client = self._client()
        pages.update_page(client, page_id=PID, is_published=True)
        client.get_page_by_id.assert_not_called()
        assert client.update_page.called

    def test_refuses_when_current_updated_at_is_unknown(self):
        """The caller asked for protection; if the page carries no updatedAt there is
        nothing to compare, so the guard says so instead of silently switching off."""
        client = make_client()  # default fixture page has no updatedAt
        with pytest.raises(ValueError, match="cannot verify"):
            pages.update_page(client, page_id=PID, content="x", expected_updated_at="2026-01-01T00:00:00.000Z")
        client.update_page.assert_not_called()

    def test_empty_value_counts_as_not_given(self):
        client = self._client()
        pages.update_page(client, page_id=PID, is_published=True, expected_updated_at="")
        client.get_page_by_id.assert_not_called()
        assert client.update_page.called

    def test_path_route_refuses_a_stale_value_with_content(self):
        client = self._client()
        with pytest.raises(ValueError, match="changed since you read it"):
            pages.update_page(
                client, path="test/page", locale="en",
                content="# A different body, also long enough to pass the shrink guard here.",
                expected_updated_at="2026-12-01T00:00:00.000Z",
            )
        client.update_page.assert_not_called()

    def test_path_route_refuses_a_stale_value_without_content(self):
        client = self._client()
        with pytest.raises(ValueError, match="changed since you read it"):
            pages.update_page(
                client, path="test/page", locale="en", is_published=True,
                expected_updated_at="2026-12-01T00:00:00.000Z",
            )
        client.update_page.assert_not_called()

    def test_path_route_accepts_the_matching_value(self):
        client = self._client()
        pages.update_page(
            client, path="test/page", locale="en", is_published=True,
            expected_updated_at=self._UPDATED_AT,
        )
        assert client.update_page.called

    def test_value_is_compared_exactly_as_the_api_returned_it(self):
        """No timestamp parsing: the caller passes the string it read. A differently
        formatted but equal instant is refused, so the docs say to pass it unchanged."""
        client = self._client()
        with pytest.raises(ValueError, match="changed since you read it"):
            pages.update_page(
                client, page_id=PID, is_published=True,
                expected_updated_at="2026-12-09T10:00:00+00:00",
            )

    def test_error_points_large_pages_to_the_full_read(self):
        client = self._client()
        with pytest.raises(ValueError, match="full=true"):
            pages.update_page(client, page_id=PID, is_published=True, expected_updated_at="2026-01-01T00:00:00.000Z")


class TestWriteToolsRequireActiveLocale:
    """#61: a write under a locale the wiki does not have must not go through."""

    CREATE = dict(path="new/page", title="New", content="content", description="desc")
    MARK = dict(
        path="a/b", source_repo="repo", source_ref="abc123", page_updated_at="2026-10-01T10:00:00.000Z"
    )

    def _create(self, client, locale):
        return pages.create_page(client, locale=locale, **self.CREATE)

    # --- create_page ---

    def test_create_page_under_an_inactive_locale_writes_nothing_and_names_the_active_ones(self):
        client = make_client()
        with pytest.raises(ValueError, match="not an active locale") as err:
            self._create(client, "de")
        assert type(err.value) is ValueError
        assert '"de-DE"' in str(err.value)
        client.create_page.assert_not_called()

    def test_create_page_logs_no_history_when_refused(self):
        client = make_client()
        with pytest.raises(ValueError):
            pages.create_page(client, locale="de", source_ref="abc123", source_repo="r", **self.CREATE)
        assert history.get_page_history("new/page") == []

    @pytest.mark.parametrize("locale", ["en", "de-DE"])
    def test_create_page_under_an_active_locale_still_works(self, locale):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        self._create(client, locale)
        client.create_page.assert_called_once()

    def test_create_page_with_a_malformed_locale_keeps_the_format_error(self):
        client = make_client()
        with pytest.raises(ValueError, match="valid language code"):
            self._create(client, "not a locale!")
        client.active_locales.assert_not_called()

    @pytest.mark.parametrize("failure", [{"return_value": []}, {"side_effect": WikiJsError("boom")}])
    def test_create_page_goes_ahead_when_the_locale_list_is_unavailable(self, failure):
        client = make_client()
        client.active_locales.configure_mock(**failure)
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        self._create(client, "de")
        client.create_page.assert_called_once()

    # --- move_page ---

    def test_move_page_to_an_inactive_locale_moves_nothing_and_looks_nothing_up(self):
        client = make_client()
        with pytest.raises(ValueError, match="not an active locale") as err:
            pages.move_page(
                client, path="test/page", locale="en", destination_path="x/y", destination_locale="de"
            )
        assert type(err.value) is ValueError
        assert '"de-DE"' in str(err.value)
        client.move_page.assert_not_called()
        client.get_page_by_path.assert_not_called()

    @pytest.mark.parametrize("destination_locale", ["en", "de-DE"])
    def test_move_page_to_an_active_locale_still_works(self, destination_locale):
        client = make_client()
        client.move_page.return_value = {"ok": True}
        pages.move_page(
            client, page_id=PID, destination_path="x/y", destination_locale=destination_locale
        )
        client.move_page.assert_called_once()

    @pytest.mark.parametrize("failure", [{"return_value": []}, {"side_effect": WikiJsError("boom")}])
    def test_move_page_goes_ahead_when_the_locale_list_is_unavailable(self, failure):
        client = make_client()
        client.active_locales.configure_mock(**failure)
        client.move_page.return_value = {"ok": True}
        pages.move_page(client, page_id=PID, destination_path="x/y", destination_locale="de")
        client.move_page.assert_called_once()

    def test_move_page_keeps_the_source_locale_miss_message(self):
        """Only the destination is a write target. A source under an inactive locale
        goes through the #59 lookup hint, not through the refusal of a write."""
        client = make_client(get_page_by_path=MagicMock(return_value=None))
        client.page_exists.side_effect = lambda path, code: code == "de-DE"
        with pytest.raises(ValueError) as err:
            pages.move_page(
                client, path="test/page", locale="de", destination_path="x/y", destination_locale="de-DE"
            )
        text = str(err.value)
        assert "Page not found" in text
        assert 'The page exists in: "de-DE"' in text
        assert "Nothing was written" not in text
        client.move_page.assert_not_called()

    # --- a locale switched on since the list was read ---

    def test_a_locale_enabled_in_the_meantime_is_not_refused(self):
        client = make_client()
        lists = iter([["en", "de-DE"], ["en", "de-DE", "fr"]])
        client.active_locales.side_effect = lambda: next(lists)
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        self._create(client, "fr")
        client.refresh_locales.assert_called_once()
        client.create_page.assert_called_once()

    def test_the_list_is_only_refreshed_on_a_miss(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        self._create(client, "de-DE")
        client.refresh_locales.assert_not_called()

    def test_a_refusal_stands_when_the_confirming_read_fails(self):
        """Only a list that was read again may overturn the first verdict."""
        client = make_client()
        answers = iter([["en", "de-DE"], WikiJsError("boom")])

        def lookup():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        client.active_locales.side_effect = lookup
        with pytest.raises(ValueError, match="not an active locale"):
            self._create(client, "de")
        client.create_page.assert_not_called()

    def test_a_failed_read_earlier_does_not_let_a_write_skip_the_check(self):
        """A baseline run that hit a down wiki must not leave the next create unchecked."""
        import json

        calls = []
        good = {"site": {"id": SITE_ID, "locales": {"active": ["en", "de-DE"]}}}

        def handler(request):
            calls.append(request)
            if request.url.path == "/_api/bootstrap":
                first = len([c for c in calls if c.url.path == "/_api/bootstrap"]) == 1
                return httpx.Response(401, json={"message": "no"}) if first else httpx.Response(200, json=good)
            return httpx.Response(500, content=json.dumps({"message": request.url.path}))

        client = WikiJsClient(
            "https://wiki.example.com", "t", transport=httpx.MockTransport(handler), sleep=lambda _s: None
        )
        pages.mark_verified(client=client, locale="de", **self.MARK)  # the wiki failed: marked locally
        with pytest.raises(ValueError, match="not an active locale"):
            pages.create_page(client, locale="de", **self.CREATE)
        assert not [c for c in calls if c.method == "POST"]

    def test_create_and_move_ask_the_wiki_afresh_but_mark_verified_accepts_a_remembered_failure(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        client.move_page.return_value = {"ok": True}
        self._create(client, "en")
        pages.move_page(client, page_id=PID, destination_path="x/y", destination_locale="en")
        assert [c.kwargs for c in client.active_locales.call_args_list] == [{}, {}]
        marked = make_client()
        pages.mark_verified(client=marked, locale="en", **self.MARK)
        marked.active_locales.assert_called_once_with(remembered_failure_ok=True)

    # --- translation links ---

    def test_create_page_refuses_a_translation_link_under_an_inactive_locale(self):
        client = make_client()
        with pytest.raises(ValueError, match="not an active locale"):
            pages.create_page(
                client, locale="de-DE", locale_relations=[{"locale": "de", "path": "x/y"}], **self.CREATE
            )
        client.create_page.assert_not_called()

    def test_create_page_accepts_translation_links_under_active_locales(self):
        client = make_client()
        client.create_page.return_value = {"id": NEW_PID, "path": "new/page", "title": "New"}
        pages.create_page(
            client, locale="de-DE", locale_relations=[{"locale": "en", "path": "x/y"}], **self.CREATE
        )
        client.create_page.assert_called_once()

    def test_the_refusal_says_which_translation_link_is_meant(self):
        client = make_client()
        with pytest.raises(ValueError) as err:
            pages.create_page(
                client, locale="de-DE", locale_relations=[{"locale": "de", "path": "x/y"}], **self.CREATE
            )
        assert type(err.value) is ValueError
        assert str(err.value).startswith('localeRelations entry "x/y": "de" is not an active locale')

    def test_update_page_refuses_a_translation_link_under_an_inactive_locale(self):
        client = make_client()
        with pytest.raises(ValueError, match="not an active locale"):
            pages.update_page(client, page_id=PID, locale_relations=[{"locale": "de", "path": "x/y"}])
        client.update_page.assert_not_called()

    # --- mark_verified ---

    def test_mark_verified_under_an_inactive_locale_records_nothing(self):
        client = make_client()
        with pytest.raises(ValueError, match="not an active locale") as err:
            pages.mark_verified(client=client, locale="de", **self.MARK)
        assert type(err.value) is ValueError
        assert '"de-DE"' in str(err.value)
        assert history.get_verified_refs(page_path="a/b") == []

    def test_mark_verified_asks_nothing_when_a_required_value_is_missing(self):
        client = make_client()
        with pytest.raises(ValueError, match="source_ref is required"):
            pages.mark_verified(client=client, locale="de-DE", **{**self.MARK, "source_ref": " "})
        client.active_locales.assert_not_called()

    def test_mark_verified_under_an_active_locale_still_records(self):
        pages.mark_verified(client=make_client(), locale="de-DE", **self.MARK)
        assert history.get_verified_refs(page_path="a/b", locale="de-DE")[0]["source_ref"] == "abc123"

    def test_mark_verified_without_a_client_stays_local(self):
        """doc-check marks pages it has just read; it passes no client and asks nothing."""
        pages.mark_verified(locale="de", **self.MARK)
        assert history.get_verified_refs(page_path="a/b", locale="de")[0]["source_ref"] == "abc123"

    @pytest.mark.parametrize("failure", [{"return_value": []}, {"side_effect": WikiJsError("boom")}])
    def test_mark_verified_goes_ahead_when_the_locale_list_is_unavailable(self, failure):
        client = make_client()
        client.active_locales.configure_mock(**failure)
        pages.mark_verified(client=client, locale="de", **self.MARK)
        assert history.get_verified_refs(page_path="a/b", locale="de")

    def test_mark_verified_never_writes_to_the_wiki(self):
        client = make_client()
        pages.mark_verified(client=client, locale="de-DE", **self.MARK)
        for name in ("create_page", "update_page", "move_page", "delete_page"):
            getattr(client, name).assert_not_called()
