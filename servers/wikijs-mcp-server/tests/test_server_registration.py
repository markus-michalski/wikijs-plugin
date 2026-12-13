"""Server-level smoke tests: import, tool registration, error-wrapping behaviour."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

EXPECTED_TOOLS = {
    "wikijs_create_page",
    "wikijs_get_page",
    "wikijs_list_pages",
    "wikijs_search_pages",
    "wikijs_update_page",
    "wikijs_delete_page",
    "wikijs_move_page",
    "wikijs_get_page_history",
    "wikijs_mark_verified",
    "wikijs_get_verified_refs",
    "wikijs_list_page_versions",
    "wikijs_get_page_version",
    "wikijs_list_deleted_pages",
    "wikijs_restore_page",
    "wikijs_list_tags",
    "wikijs_render_page",
}


def test_server_module_imports_without_credentials(monkeypatch):
    """`import server` must not require WIKIJS_API_URL/WIKIJS_API_TOKEN — the
    client is constructed lazily on first tool call (see server._get_client)."""
    monkeypatch.delenv("WIKIJS_API_URL", raising=False)
    monkeypatch.delenv("WIKIJS_API_TOKEN", raising=False)
    import server  # noqa: F401 — import success is the assertion


def test_importing_server_does_not_touch_the_page_history_db(monkeypatch):
    """Regression test: `import server` must not touch the page-history DB at
    all — the schema is ensured lazily on first real DB use inside
    db.db_connection(), not at import time. A prior version called
    db.init_db() unconditionally at module scope, which (a) created a real
    ~/.wikijs-plugin/wikijs-plugin.db on every `import server` including in
    tests, defeating conftest.py's per-test DB isolation for anything that
    imports server before its own fixtures run, and (b) meant a broken/
    unwritable DB path took down all 7 unrelated Wiki.js tools at import
    time instead of only degrading page-history logging."""
    import sys

    import tools.db as db_module

    def _fail(*a, **kw):
        raise AssertionError("import server must not touch the page-history DB")

    monkeypatch.setattr(db_module, "init_db", _fail)
    monkeypatch.setattr(db_module, "db_connection", _fail)
    monkeypatch.setattr(db_module, "get_connection", _fail)
    sys.modules.pop("server", None)

    import server  # noqa: F401


def test_all_tools_registered():
    from server import mcp

    async def _list():
        return await mcp.list_tools()

    tools = asyncio.run(_list())
    names = {t.name for t in tools}
    missing = EXPECTED_TOOLS - names
    assert not missing, f"Missing registered tools: {sorted(missing)}"


@pytest.fixture(autouse=True)
def wiki(monkeypatch):
    """A fake wiki with the locales en and de-DE for every tool call in this module.

    Tools build their client before they validate, so without it a test would
    depend on the credentials of whoever runs it (the CI runner has none).
    A test that needs a different client sets its own.
    """
    import server

    fake = MagicMock()
    fake.active_locales.return_value = ["en", "de-DE"]
    monkeypatch.setattr(server, "_client", fake)
    return fake


def test_every_locale_parameter_names_the_german_locale():
    """#59: the German locale is "de-DE". Every tool that takes a locale says so,
    and none offers a bare "de", which no page in the wiki carries."""
    from server import mcp

    async def _list():
        return await mcp.list_tools()

    checked = []
    for tool in asyncio.run(_list()):
        params = set((tool.input_schema or {}).get("properties", {}))
        if not params & {"locale", "destinationLocale"}:
            continue
        checked.append(tool.name)
        description = tool.description or ""
        assert '"de-DE"' in description, f"{tool.name} does not name the German locale"
        assert '"de"' not in description, f'{tool.name} still offers a bare "de"'
    assert "wikijs_get_page" in checked


def test_write_tool_descriptions_say_the_locale_must_be_active():
    """#61: create_page, move_page and mark_verified refuse a locale the wiki does not
    have, and their descriptions say so before a caller runs into it."""
    import re

    from server import mcp

    async def _list():
        return await mcp.list_tools()

    wanted = [
        ("wikijs_create_page", "locale"),
        ("wikijs_create_page", "localeRelations"),
        ("wikijs_update_page", "localeRelations"),
        ("wikijs_move_page", "destinationLocale"),
        ("wikijs_mark_verified", "locale"),
    ]
    descriptions = {t.name: t.description or "" for t in asyncio.run(_list())}
    for name, param in wanted:
        # The parameter's line plus the lines indented deeper than it (its continuation).
        line = re.search(rf"^[ ]*{param}: .*(?:\n[ ]{{8,}}\S.*)*", descriptions[name], re.MULTILINE)
        assert line, f"{name} has no {param} line"
        assert "active" in line.group(0), f"{name}.{param} does not say the locale must be active"


def test_validate_locale_docstring_names_the_german_locale():
    from tools.validation import validate_locale

    doc = validate_locale.__doc__ or ""
    assert '"de-DE"' in doc
    assert '"de"' not in doc


def test_tool_error_is_wrapped_not_raised(monkeypatch):
    """A ValueError raised inside a tool handler (e.g. missing id/path) must
    come back as an MCP error result, not propagate as a Python exception —
    verifies pages.py can rely on plain `raise ValueError(...)` without a
    hand-rolled error handler."""
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    # The tool builds its client before it validates; without this the outcome
    # depends on whether credentials exist on the machine (and a real client
    # would be left in server._client).
    monkeypatch.setattr(server, "_get_client", lambda: MagicMock())

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_page", {})

    result = asyncio.run(_call())
    assert result.is_error


def test_locale_hint_reaches_the_mcp_caller(monkeypatch):
    """#59: the hint must survive the MCP error wrapping, not only pages.py."""
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    fake_client = MagicMock()
    fake_client.active_locales.return_value = ["en", "de-DE"]
    fake_client.get_page_by_path.side_effect = lambda path, locale, **_: (
        {"id": "x", "path": path, "locale": locale} if locale == "de-DE" else None
    )
    monkeypatch.setattr(server, "_get_client", lambda: fake_client)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "wikijs_get_page", {"path": "osticket/api-endpoints", "locale": "de"}
            )

    result = asyncio.run(_call())
    assert result.is_error
    text = " ".join(getattr(block, "text", "") for block in result.content)
    assert "not an active locale" in text
    assert '"de-DE"' in text


def _call_get_page_with(monkeypatch, error: Exception):
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    fake_client = MagicMock()
    fake_client.get_page_by_id.side_effect = error
    monkeypatch.setattr(server, "_get_client", lambda: fake_client)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "wikijs_get_page", {"id": "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a"}
            )

    result = asyncio.run(_call())
    assert result.is_error
    return " ".join(getattr(block, "text", "") for block in result.content)


def test_wiki_error_text_reaches_the_mcp_caller(monkeypatch):
    from tools.client import WikiJsError

    text = _call_get_page_with(monkeypatch, WikiJsError("Wiki.js API error (HTTP 403): forbidden"))
    assert "HTTP 403" in text


def test_unexpected_error_text_stays_hidden(monkeypatch):
    text = _call_get_page_with(monkeypatch, KeyError("internal detail"))
    assert "internal detail" not in text


def test_value_error_subclasses_from_libraries_stay_hidden(monkeypatch):
    """A JSONDecodeError or UnicodeDecodeError is a ValueError, but a bug, not a message for the caller."""
    import json

    try:
        json.loads("{broken")
    except json.JSONDecodeError as exc:
        error = exc
    assert "Expecting property name" not in _call_get_page_with(monkeypatch, error)
    assert "codec" not in _call_get_page_with(monkeypatch, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "codec"))


def test_missing_credentials_text_reaches_the_mcp_caller(monkeypatch):
    """Without credentials the caller must see the setup hint, not a generic error."""
    import server
    from mcp.client import Client
    from tools.config import MissingCredentialsError

    def _no_client():
        raise MissingCredentialsError("Missing required environment variables WIKIJS_API_URL / WIKIJS_API_TOKEN.")

    monkeypatch.setattr(server, "_get_client", _no_client)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_list_tags", {})

    result = asyncio.run(_call())
    assert result.is_error
    assert "WIKIJS_API_TOKEN" in " ".join(getattr(block, "text", "") for block in result.content)


def test_validation_error_text_reaches_the_mcp_caller(monkeypatch):
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    # The tool builds its client before it validates; keep the test independent of local credentials.
    monkeypatch.setattr(server, "_get_client", lambda: MagicMock())

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_page", {})

    result = asyncio.run(_call())
    assert result.is_error
    assert '"id" or "path"' in " ".join(getattr(block, "text", "") for block in result.content)


def test_every_registered_tool_goes_through_the_error_wrapper():
    """A tool registered with a bare @mcp.tool would hide its error texts again."""
    from server import mcp

    tools = mcp._tool_manager.list_tools()
    assert tools
    unwrapped = [t.name for t in tools if not hasattr(t.fn, "__wrapped__")]
    assert not unwrapped, f"registered without _tool(): {unwrapped}"


def test_tool_wrapper_refuses_async_tools():
    import pytest
    import server

    async def _async_tool() -> None: ...

    with pytest.raises(TypeError, match="synchronous"):
        server._tool()(_async_tool)


def test_tool_success_returns_structured_content(monkeypatch):
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    fake_client = MagicMock()
    page_id = "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a"
    fake_client.get_page_by_id.return_value = {
        "id": page_id, "path": "a", "title": "A", "description": "", "content": "c",
        "contentType": "markdown", "isPublished": True, "locale": "en",
    }
    monkeypatch.setattr(server, "_get_client", lambda: fake_client)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_page", {"id": page_id})

    result = asyncio.run(_call())
    assert not result.is_error
    assert result.structured_content["id"] == page_id


def test_update_page_tool_passes_expected_updated_at_to_the_handler(monkeypatch):
    """#41: the MCP parameter must reach pages.update_page. Dropping the wiring
    would switch the concurrency guard off while every handler-level test stays green."""
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    seen: dict = {}

    def _fake_update(client, **kwargs):
        seen.update(kwargs)
        return {"message": "ok"}

    monkeypatch.setattr(server, "_get_client", lambda: MagicMock())
    monkeypatch.setattr(server.pages, "update_page", _fake_update)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "wikijs_update_page",
                {"id": "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a", "isPublished": True,
                 "expectedUpdatedAt": "2026-12-09T10:00:00.000Z"},
            )

    assert not asyncio.run(_call()).is_error
    assert seen["expected_updated_at"] == "2026-12-09T10:00:00.000Z"


def test_get_page_tool_passes_full_to_the_handler(monkeypatch):
    """#40: the `full` parameter must reach pages.get_page."""
    from unittest.mock import MagicMock

    import server
    from mcp.client import Client

    seen: dict = {}

    def _fake_get(client, **kwargs):
        seen.update(kwargs)
        return {"id": "x"}

    monkeypatch.setattr(server, "_get_client", lambda: MagicMock())
    monkeypatch.setattr(server.pages, "get_page", _fake_get)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_page", {"path": "a/b", "locale": "de-DE", "full": True})

    assert not asyncio.run(_call()).is_error
    assert seen["full"] is True


def test_get_page_history_tool_requires_no_wikijs_client(monkeypatch):
    """wikijs_get_page_history is a local DB read — must work without ever
    touching _get_client()/Wiki.js credentials."""
    import server
    from mcp.client import Client
    from tools.history import log_page_change

    def _fail(*a, **kw):
        raise AssertionError("wikijs_get_page_history must not construct a WikiJsClient")

    monkeypatch.setattr(server, "_get_client", _fail)
    log_page_change(page_path="mcp/wikijs-plugin", locale="de", source_ref="abc123")

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_page_history", {"path": "mcp/wikijs-plugin"})

    result = asyncio.run(_call())
    assert not result.is_error
    assert result.structured_content["entries"][0]["source_ref"] == "abc123"


def test_get_verified_refs_never_builds_a_client(monkeypatch):
    """The read side is local only: no credentials, no wiki."""
    import server
    from mcp.client import Client

    def _fail(*a, **kw):
        raise AssertionError("wikijs_get_verified_refs must not construct a WikiJsClient")

    monkeypatch.setattr(server, "_get_client", _fail)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_verified_refs", {"path": "mcp/wikijs-plugin"})

    assert not asyncio.run(_call()).is_error


def test_mark_verified_only_asks_the_wiki_for_its_locales(wiki):
    """mark_verified checks the locale and records locally. It never changes a page,
    so the baseline run can mark passing pages without rewriting them on Wiki.js."""
    import server
    from mcp.client import Client

    async def _call():
        async with Client(server.mcp) as client:
            marked = await client.call_tool(
                "wikijs_mark_verified",
                {
                    "path": "mcp/wikijs-plugin", "locale": "de-DE", "sourceRepo": "wikijs-plugin",
                    "sourceRef": "abc123", "pageUpdatedAt": "2026-10-01T10:00:00.000Z",
                },
            )
            listed = await client.call_tool("wikijs_get_verified_refs", {"path": "mcp/wikijs-plugin"})
            return marked, listed

    marked, listed = asyncio.run(_call())
    assert not marked.is_error
    assert not listed.is_error
    entry = listed.structured_content["entries"][0]
    assert entry["source_ref"] == "abc123"
    assert entry["page_updated_at"] == "2026-10-01T10:00:00.000Z"
    wiki.active_locales.assert_called_once()
    for name in ("create_page", "update_page", "move_page", "delete_page", "get_page_by_path"):
        getattr(wiki, name).assert_not_called()


def test_mark_verified_still_works_without_credentials(monkeypatch):
    """The baseline run must not need the wiki: with no credentials the locale is
    not checked and the marker is written locally, as before #61."""
    import server
    from tools.config import MissingCredentialsError

    def _no_credentials():
        raise MissingCredentialsError("WIKIJS_API_URL is not set")

    monkeypatch.setattr(server, "_get_client", _no_credentials)
    result = _mark_call(locale="de")
    assert not result.is_error

    from tools import history

    assert history.get_verified_refs(page_path="p", locale="de")[0]["source_ref"] == "abc"


def test_mark_verified_refuses_a_locale_the_wiki_does_not_have_and_says_why():
    result = _mark_call(locale="de")
    assert result.is_error
    text = " ".join(getattr(block, "text", "") for block in result.content)
    assert "not an active locale" in text
    assert '"de-DE"' in text


def _mark_call(**overrides):
    import server
    from mcp.client import Client

    args = {
        "path": "p", "locale": "de-DE", "sourceRepo": "r", "sourceRef": "abc",
        "pageUpdatedAt": "2026-10-01T10:00:00.000Z",
    }
    args.update(overrides)

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_mark_verified", args)

    return asyncio.run(_call())


def test_mark_verified_rejects_empty_ref():
    assert _mark_call(sourceRef="").is_error


def test_mark_verified_rejects_missing_page_state():
    assert _mark_call(pageUpdatedAt="").is_error


def test_mark_verified_rejects_invalid_locale():
    assert _mark_call(locale="not a locale!").is_error


def test_mark_verified_normalizes_leading_slash_to_the_page_path():
    """The URL form '/mcp/foo' and the API form 'mcp/foo' must hit the same row,
    otherwise the baseline keeps reporting a verified page as unchecked."""
    import server
    from mcp.client import Client

    assert not _mark_call(path="/mcp/foo").is_error

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool("wikijs_get_verified_refs", {"path": "mcp/foo"})

    entries = asyncio.run(_call()).structured_content["entries"]
    assert [e["page_path"] for e in entries] == ["mcp/foo"]


def test_mark_verified_rejects_path_traversal_and_double_slash():
    assert _mark_call(path="a/../b").is_error
    assert _mark_call(path="a//b").is_error


def test_mark_verified_rejects_paths_that_could_only_create_orphan_keys():
    """'//foo' must not be stored as '/foo', and 'foo/' or inner whitespace never match
    the path wikijs_list_pages returns, so the baseline would report the page unchecked forever."""
    assert _mark_call(path="//foo").is_error
    assert _mark_call(path="foo/").is_error
    assert _mark_call(path="/foo/ ").is_error
    assert _mark_call(path="foo bar").is_error
    assert _mark_call(path="/").is_error


def test_page_history_tool_describes_the_verified_field():
    import server

    assert "verified" in (server.wikijs_get_page_history.__doc__ or "")


def test_move_page_tool_notes_that_verified_refs_stay_on_the_old_path():
    import server

    doc = server.wikijs_move_page.__doc__ or ""
    assert "verified" in doc.lower()


def test_the_chat_client_retries_once_so_a_tool_call_never_stalls_for_minutes(monkeypatch):
    """A tool call waits for the wiki while the user waits for the answer: three retries of a
    30 s timeout would block it for about two minutes. The unattended doc-check keeps the
    default of three."""
    import server
    from tools.client import MAX_RETRIES

    monkeypatch.setenv("WIKIJS_API_URL", "https://wiki.example.com")
    monkeypatch.setenv("WIKIJS_API_TOKEN", "token")
    monkeypatch.setenv("WIKIJS_SITE_ID", "40a75b1e-4ef8-44fe-9d65-92d7b0e243df")
    monkeypatch.setattr(server, "_client", None)

    assert server._get_client()._max_retries == server.CHAT_MAX_RETRIES == 1
    assert server.CHAT_MAX_RETRIES < MAX_RETRIES


def test_create_page_locale_hint_reaches_the_mcp_caller(wiki):
    """#61: the refusal text survives the MCP error wrapping, and nothing was written."""
    import server
    from mcp.client import Client

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "wikijs_create_page",
                {
                    "path": "a/b", "title": "T", "content": "c", "description": "d", "locale": "de",
                },
            )

    result = asyncio.run(_call())
    assert result.is_error
    text = " ".join(getattr(block, "text", "") for block in result.content)
    assert "not an active locale" in text
    assert '"de-DE"' in text
    wiki.create_page.assert_not_called()


def test_move_page_locale_hint_reaches_the_mcp_caller(wiki):
    import server
    from mcp.client import Client

    async def _call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "wikijs_move_page",
                {
                    "id": "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a", "destinationPath": "x/y",
                    "destinationLocale": "de",
                },
            )

    result = asyncio.run(_call())
    assert result.is_error
    text = " ".join(getattr(block, "text", "") for block in result.content)
    assert "not an active locale" in text
    assert '"de-DE"' in text
    wiki.move_page.assert_not_called()
