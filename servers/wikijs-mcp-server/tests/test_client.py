"""Tests for the Wiki.js 3 REST API client."""
from __future__ import annotations

import json

import httpx
import pytest
from tools.client import WikiJsClient, WikiJsError, path_hash
from tools.validation import CHARACTER_LIMIT, TRUNCATION_MARKER

SITE_ID = "40a75b1e-4ef8-44fe-9d65-92d7b0e243df"
PAGE_ID = "309a0d75-e06d-4ab3-a8cf-9dae8f27c85a"
BASE_URL = "https://wiki.example.com"


class Recorder:
    """Routes MockTransport requests by "METHOD /path" and records them."""

    def __init__(self, routes: dict[str, object] | None = None) -> None:
        self.routes = routes or {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.method} {request.url.path}"
        if key == "GET /_api/bootstrap" and key not in self.routes:
            return httpx.Response(200, json={"site": {"id": SITE_ID}})
        if key not in self.routes:
            return httpx.Response(404, json={"statusCode": 404, "message": f"no route {key}"})
        result = self.routes[key]
        if callable(result):
            return result(request)
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)

    def calls(self, key: str) -> list[httpx.Request]:
        method, path = key.split(" ", 1)
        return [r for r in self.requests if r.method == method and r.url.path == path]


def make_client(routes: dict[str, object] | None = None, base_url: str = BASE_URL, **kwargs):
    recorder = Recorder(routes)
    # Never wait on the wall clock in tests; retry timing is asserted explicitly where it matters.
    kwargs.setdefault("sleep", lambda _seconds: None)
    client = WikiJsClient(base_url, "test-token", transport=httpx.MockTransport(recorder), **kwargs)
    return client, recorder


def body_of(request: httpx.Request):
    return json.loads(request.content)


class TestPathHash:
    # Reference values computed with the upstream JS implementation (cyrb53).
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("home", "1867eaf483ceab"),
            ("oxid7/pdf-invoice/templates", "14ab9776295947"),
            ("über/größe", "10179a0b0ce370"),
        ],
    )
    def test_matches_upstream(self, path, expected):
        assert path_hash(path) == expected

    def test_leading_slash_is_ignored(self):
        assert path_hash("/home") == path_hash("home")


class TestSiteResolution:
    def test_resolves_site_id_via_bootstrap_with_hostname(self):
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/search": {"results": [], "totalHits": 0}})
        client.search_pages("hello")
        bootstrap = rec.calls("GET /_api/bootstrap")
        assert len(bootstrap) == 1
        assert bootstrap[0].url.params["hostname"] == "wiki.example.com"

    def test_site_id_is_cached(self):
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/search": {"results": [], "totalHits": 0}})
        client.search_pages("one")
        client.search_pages("two")
        assert len(rec.calls("GET /_api/bootstrap")) == 1

    def test_explicit_site_id_skips_bootstrap(self):
        recorder = Recorder({f"GET /_api/sites/{SITE_ID}/pages/search": {"results": [], "totalHits": 0}})
        client = WikiJsClient(
            BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder)
        )
        client.search_pages("hello")
        assert recorder.calls("GET /_api/bootstrap") == []

    def test_base_url_with_subpath_and_trailing_slash(self):
        recorder = Recorder({"GET /wiki/_api/bootstrap": {"site": {"id": SITE_ID}}})
        client = WikiJsClient(
            "https://example.com/wiki/", "t", transport=httpx.MockTransport(recorder)
        )
        with pytest.raises(WikiJsError):  # search route unknown, but bootstrap path must be right
            client.search_pages("hello")
        assert recorder.calls("GET /wiki/_api/bootstrap")

    def test_missing_site_in_bootstrap_raises(self):
        client, _ = make_client({"GET /_api/bootstrap": {"site": None}})
        with pytest.raises(WikiJsError, match="site"):
            client.search_pages("hello")


class TestActiveLocales:
    """#59: the wiki's active locales, so a miss under "de" can point to "de-DE"."""

    SITE = {"id": SITE_ID, "locales": {"primary": "en", "active": ["en", "de-DE"]}}
    BOOTSTRAP = {"site": SITE}

    def test_reads_active_locales_from_bootstrap(self):
        client, _ = make_client({"GET /_api/bootstrap": self.BOOTSTRAP})
        assert client.active_locales() == ["en", "de-DE"]

    def test_shares_one_bootstrap_call_with_the_site_id(self):
        client, rec = make_client(
            {
                "GET /_api/bootstrap": self.BOOTSTRAP,
                f"GET /_api/sites/{SITE_ID}/pages/search": {"results": [], "totalHits": 0},
            }
        )
        client.search_pages("hello")
        client.active_locales()
        client.active_locales()
        assert len(rec.calls("GET /_api/bootstrap")) == 1

    def test_explicit_site_id_reads_the_locales_of_that_site_not_of_the_hostname(self):
        recorder = Recorder(
            {
                # The hostname maps to ANOTHER site; it must not be consulted.
                "GET /_api/bootstrap": {"site": {"id": "other", "locales": {"active": ["fr"]}}},
                f"GET /_api/sites/{SITE_ID}": {"id": SITE_ID, "locales": {"active": ["en", "de-DE"]}},
            }
        )
        client = WikiJsClient(BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder))
        assert client.active_locales() == ["en", "de-DE"]
        assert client.active_locales() == ["en", "de-DE"]
        assert client.site_id == SITE_ID
        assert recorder.calls("GET /_api/bootstrap") == []
        assert len(recorder.calls(f"GET /_api/sites/{SITE_ID}")) == 1

    def test_explicit_site_id_without_an_answer_is_asked_once(self):
        # No route for the site: the Recorder answers 404.
        recorder = Recorder()
        client = WikiJsClient(BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder))
        assert client.active_locales() == []
        assert client.active_locales() == []
        assert len(recorder.calls(f"GET /_api/sites/{SITE_ID}")) == 1

    def test_explicit_site_id_the_token_may_not_read_is_asked_once(self):
        recorder = Recorder({f"GET /_api/sites/{SITE_ID}": httpx.Response(403, json={"message": "forbidden"})})
        client = WikiJsClient(BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder))
        assert client.active_locales() == []
        assert client.active_locales() == []
        assert len(recorder.calls(f"GET /_api/sites/{SITE_ID}")) == 1

    def test_explicit_site_id_with_a_server_error_is_raised_and_asked_again(self):
        answers = iter([httpx.Response(500, json={"message": "boom"}), httpx.Response(200, json=self.SITE)])
        recorder = Recorder({f"GET /_api/sites/{SITE_ID}": lambda _request: next(answers)})
        client = WikiJsClient(BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder))
        with pytest.raises(WikiJsError):
            client.active_locales()
        assert client.active_locales() == ["en", "de-DE"]

    def test_refresh_picks_up_a_locale_switched_on_since(self):
        """#61: the list is cached per process; a write must not be refused for a stale one."""
        sites = iter(
            [
                httpx.Response(200, json={"site": {"id": SITE_ID, "locales": {"active": ["en"]}}}),
                httpx.Response(200, json={"site": {"id": SITE_ID, "locales": {"active": ["en", "fr"]}}}),
            ]
        )
        client, rec = make_client({"GET /_api/bootstrap": lambda _request: next(sites)})
        assert client.active_locales() == ["en"]
        assert client.active_locales() == ["en"]
        client.refresh_locales()
        assert client.active_locales() == ["en", "fr"]
        assert len(rec.calls("GET /_api/bootstrap")) == 2

    def test_refresh_picks_up_a_locale_switched_on_since_with_an_explicit_site_id(self):
        sites = iter(
            [
                httpx.Response(200, json={"id": SITE_ID, "locales": {"active": ["en"]}}),
                httpx.Response(200, json={"id": SITE_ID, "locales": {"active": ["en", "fr"]}}),
            ]
        )
        recorder = Recorder({f"GET /_api/sites/{SITE_ID}": lambda _request: next(sites)})
        client = WikiJsClient(BASE_URL, "t", site_id=SITE_ID, transport=httpx.MockTransport(recorder))
        assert client.active_locales() == ["en"]
        assert client.active_locales() == ["en"]
        client.refresh_locales()
        assert client.active_locales() == ["en", "fr"]
        assert len(recorder.calls(f"GET /_api/sites/{SITE_ID}")) == 2

    def test_refresh_keeps_the_resolved_site_id(self):
        client, rec = make_client({"GET /_api/bootstrap": self.BOOTSTRAP})
        assert client.site_id == SITE_ID
        client.refresh_locales()
        assert client.site_id == SITE_ID
        assert len(rec.calls("GET /_api/bootstrap")) == 1

    def test_a_failed_read_is_remembered_for_callers_that_accept_it(self, monkeypatch):
        """#61: a baseline run marking N pages must not wait for the timeout N times."""
        now = [1000.0]
        monkeypatch.setattr("tools.client.time.monotonic", lambda: now[0])
        answers = iter([httpx.Response(401, json={"message": "no"}), httpx.Response(200, json=self.BOOTSTRAP)])
        client, rec = make_client({"GET /_api/bootstrap": lambda _request: next(answers)})
        with pytest.raises(WikiJsError):
            client.active_locales(remembered_failure_ok=True)
        with pytest.raises(WikiJsError):
            client.active_locales(remembered_failure_ok=True)
        assert len(rec.calls("GET /_api/bootstrap")) == 1
        now[0] += 61
        assert client.active_locales(remembered_failure_ok=True) == ["en", "de-DE"]
        assert len(rec.calls("GET /_api/bootstrap")) == 2

    def test_any_failed_read_is_remembered_not_only_a_systemic_one(self):
        """A read timeout or a 500 from a hanging proxy costs the same wait."""
        answers = iter([httpx.Response(500, json={"message": "boom"}), httpx.Response(200, json=self.BOOTSTRAP)])
        client, rec = make_client({"GET /_api/bootstrap": lambda _request: next(answers)})
        with pytest.raises(WikiJsError, match="500"):
            client.active_locales(remembered_failure_ok=True)
        with pytest.raises(WikiJsError, match="500") as again:
            client.active_locales(remembered_failure_ok=True)
        assert len(rec.calls("GET /_api/bootstrap")) == 1
        assert not again.value.systemic, "a remembered failure keeps the flag of the original one"
        assert again.value.status_code == 500

    def test_a_remembered_failure_never_holds_back_a_caller_that_needs_the_wiki(self):
        """#61: create/move ask again, so a wiki that is back is not ignored."""
        answers = iter([httpx.Response(401, json={"message": "no"}), httpx.Response(200, json=self.BOOTSTRAP)])
        client, _ = make_client({"GET /_api/bootstrap": lambda _request: next(answers)})
        with pytest.raises(WikiJsError):
            client.active_locales(remembered_failure_ok=True)
        assert client.active_locales() == ["en", "de-DE"]
        # The successful read cleared the failure: a caller that accepts one gets the list.
        assert client.active_locales(remembered_failure_ok=True) == ["en", "de-DE"]

    def test_a_remembered_failure_is_raised_as_a_new_error_each_time(self):
        client, _ = make_client({"GET /_api/bootstrap": httpx.Response(401, json={"message": "no"})})
        errors = []
        for _ in range(3):
            with pytest.raises(WikiJsError) as err:
                client.active_locales(remembered_failure_ok=True)
            errors.append(err.value)
        assert len({id(e) for e in errors}) == 3
        assert all("401" in str(e) for e in errors)

    def test_refresh_also_forgets_a_remembered_failure(self):
        answers = iter([httpx.Response(401, json={"message": "no"}), httpx.Response(200, json=self.BOOTSTRAP)])
        client, _ = make_client({"GET /_api/bootstrap": lambda _request: next(answers)})
        with pytest.raises(WikiJsError):
            client.active_locales(remembered_failure_ok=True)
        client.refresh_locales()
        assert client.active_locales(remembered_failure_ok=True) == ["en", "de-DE"]

    def test_bootstrap_without_a_site_is_not_cached(self):
        """A wiki that was not ready yet must be asked again, not stay unreadable."""
        answers = iter([{"site": {}}, self.BOOTSTRAP])
        client, rec = make_client({"GET /_api/bootstrap": lambda _request: httpx.Response(200, json=next(answers))})
        assert client.active_locales() == []
        assert client.active_locales() == ["en", "de-DE"]
        assert len(rec.calls("GET /_api/bootstrap")) == 2

    def test_bootstrap_without_locales_gives_an_empty_list(self):
        client, _ = make_client({"GET /_api/bootstrap": {"site": {"id": SITE_ID}}})
        assert client.active_locales() == []

    def test_malformed_locales_are_ignored(self):
        client, _ = make_client(
            {"GET /_api/bootstrap": {"site": {"id": SITE_ID, "locales": {"active": ["en", 7, None]}}}}
        )
        assert client.active_locales() == ["en"]


class TestPageExists:
    """#59: the probe behind the locale hint downloads no content."""

    def route(self):
        return f"GET /_api/sites/{SITE_ID}/pages/{path_hash('a/b')}"

    def test_true_for_an_existing_page_and_asks_for_no_content(self):
        client, rec = make_client({self.route(): {"id": PAGE_ID, "path": "a/b", "locale": "de-DE"}})
        assert client.page_exists("a/b", "de-DE") is True
        request = rec.calls(self.route())[0]
        assert request.url.params["locale"] == "de-DE"
        assert request.url.params["withContent"] == "false"

    def test_false_for_a_404(self):
        client, _ = make_client({self.route(): httpx.Response(404, json={"message": "This page does not exist."})})
        assert client.page_exists("a/b", "de") is False

    def test_other_errors_are_raised(self):
        client, _ = make_client({self.route(): httpx.Response(403, json={"message": "forbidden"})})
        with pytest.raises(WikiJsError):
            client.page_exists("a/b", "en")


class TestRequest:
    def test_malformed_page_id_is_wrapped_not_leaked(self):
        client, _ = make_client()
        with pytest.raises(WikiJsError):
            client.get_page_by_id("abc\ndef")

    def test_sends_bearer_token(self):
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/search": {"results": [], "totalHits": 0}})
        client.search_pages("hello")
        assert all(r.headers["authorization"] == "Bearer test-token" for r in rec.requests)

    def test_http_error_surfaces_server_message(self):
        client, _ = make_client({
            f"GET /_api/sites/{SITE_ID}/pages/search": httpx.Response(
                401, json={"statusCode": 401, "error": "Unauthorized", "message": "Token expired"}
            )
        })
        with pytest.raises(WikiJsError, match="401.*Token expired"):
            client.search_pages("hello")

    def test_http_error_without_json_body(self):
        client, _ = make_client({
            f"GET /_api/sites/{SITE_ID}/pages/search": httpx.Response(502, text="Bad Gateway")
        })
        with pytest.raises(WikiJsError, match="502"):
            client.search_pages("hello")

    def test_raises_on_timeout(self):
        def handler(request):
            if request.url.path == "/_api/bootstrap":
                return httpx.Response(200, json={"site": {"id": SITE_ID}})
            raise httpx.TimeoutException("timed out", request=request)

        client = WikiJsClient(BASE_URL, "t", transport=httpx.MockTransport(handler))
        with pytest.raises(WikiJsError, match="timed out"):
            client.search_pages("hello")


class TestRetry:
    """An unattended run is long; a single transient failure must not abort it (#44)."""

    search = f"GET /_api/sites/{SITE_ID}/pages/search"
    ok = {"results": [], "totalHits": 0}

    def _flaky(self, fail_times, make_failure):
        """A search handler that fails the first `fail_times` calls, then succeeds.

        `make_failure` builds a fresh failure each call (or raises) so no response is reused.
        """
        state = {"n": 0}

        def handler(request):
            if request.url.path == "/_api/bootstrap":
                return httpx.Response(200, json={"site": {"id": SITE_ID}})
            state["n"] += 1
            if state["n"] <= fail_times:
                return make_failure()
            return httpx.Response(200, json=self.ok)

        return handler, state

    def _client(self, handler, **kwargs):
        sleeps: list[float] = []
        kwargs.setdefault("sleep", sleeps.append)
        kwargs.setdefault("backoff_base", 0.01)
        kwargs.setdefault("site_id", SITE_ID)
        client = WikiJsClient(BASE_URL, "t", transport=httpx.MockTransport(handler), **kwargs)
        return client, sleeps

    def test_timeout_on_an_idempotent_request_is_retried_then_succeeds(self):
        def raise_timeout():
            raise httpx.TimeoutException("slow")

        handler, state = self._flaky(1, raise_timeout)
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert state["n"] == 2
        assert len(sleeps) == 1

    def test_a_non_retryable_status_is_raised_without_retrying(self):
        handler, state = self._flaky(99, lambda: httpx.Response(403, json={"message": "nope"}))
        client, sleeps = self._client(handler)
        with pytest.raises(WikiJsError, match="403"):
            client.search_pages("hello")
        assert state["n"] == 1
        assert sleeps == []

    @pytest.mark.parametrize("status", [429, 502, 503, 504])
    def test_retryable_status_is_retried_then_succeeds(self, status):
        handler, state = self._flaky(1, lambda: httpx.Response(status, text="try later"))
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert state["n"] == 2
        assert len(sleeps) == 1

    def test_retries_are_bounded_and_then_raise(self):
        handler, state = self._flaky(99, lambda: httpx.Response(503, json={"message": "down"}))
        client, sleeps = self._client(handler, max_retries=3)
        with pytest.raises(WikiJsError, match="503"):
            client.search_pages("hello")
        assert state["n"] == 4  # one initial attempt plus three retries
        assert len(sleeps) == 3

    def test_retry_after_header_in_seconds_is_honoured(self):
        handler, state = self._flaky(
            1, lambda: httpx.Response(429, headers={"Retry-After": "7"}, json={"m": "x"})
        )
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert state["n"] == 2
        assert sleeps == [7.0]

    def test_retry_after_as_http_date_is_honoured(self):
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=12))
        handler, state = self._flaky(
            1, lambda: httpx.Response(503, headers={"Retry-After": when}, json={"m": "x"})
        )
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert state["n"] == 2
        assert len(sleeps) == 1
        assert 0 < sleeps[0] <= 12.0

    def test_a_non_idempotent_post_is_not_retried(self):
        state = {"n": 0}

        def handler(request):
            state["n"] += 1
            return httpx.Response(503, json={"message": "down"})

        client, sleeps = self._client(handler)
        with pytest.raises(WikiJsError, match="503"):
            client.create_page(path="x", title="X", content="c", description="d", locale="en",
                               editor="markdown", is_published=False, tags=[])
        assert state["n"] == 1
        assert sleeps == []

    def test_a_timeout_on_a_post_is_not_retried(self):
        state = {"n": 0}

        def handler(request):
            state["n"] += 1
            raise httpx.TimeoutException("slow")

        client, _ = self._client(handler)
        with pytest.raises(WikiJsError, match="timed out"):
            client.create_page(path="x", title="X", content="c", description="d", locale="en",
                               editor="markdown", is_published=False, tags=[])
        assert state["n"] == 1


class TestRetryDetails:
    """The numbers and the edges of the retry (#44)."""

    search = f"GET /_api/sites/{SITE_ID}/pages/search"
    ok = {"results": [], "totalHits": 0}

    def _client(self, handler, **kwargs):
        sleeps: list[float] = []
        kwargs.setdefault("sleep", sleeps.append)
        kwargs.setdefault("backoff_base", 0.01)
        kwargs.setdefault("site_id", SITE_ID)
        client = WikiJsClient(BASE_URL, "t", transport=httpx.MockTransport(handler), **kwargs)
        return client, sleeps

    def _failing(self, make_failure, fail_times=99, answer=None):
        state = {"n": 0}

        def handler(request):
            state["n"] += 1
            if state["n"] <= fail_times:
                return make_failure()
            return httpx.Response(200, json=self.ok if answer is None else answer)

        return handler, state

    def test_the_backoff_doubles_with_each_retry(self):
        handler, state = self._failing(lambda: httpx.Response(503, text="x"), fail_times=3)
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert sleeps == [0.01, 0.02, 0.04]

    def test_a_hostile_retry_after_is_capped(self):
        from tools.client import MAX_BACKOFF

        handler, _ = self._failing(
            lambda: httpx.Response(429, headers={"Retry-After": "99999"}, text="x"), fail_times=1
        )
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert sleeps == [MAX_BACKOFF]

    @pytest.mark.parametrize("value", ["soon", "", "²", "-5", "1.5"])
    def test_an_unusable_retry_after_falls_back_to_the_backoff(self, value):
        # As bytes, the way it arrives on the wire: httpx decodes a header as latin-1.
        handler, _ = self._failing(
            lambda: httpx.Response(
                429, headers=[(b"Retry-After", value.encode("latin-1"))], text="x"
            ),
            fail_times=1,
        )
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert sleeps == [0.01]

    def test_a_retry_after_date_in_the_past_waits_no_time(self):
        handler, _ = self._failing(
            lambda: httpx.Response(
                503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, text="x"
            ),
            fail_times=1,
        )
        client, sleeps = self._client(handler)
        client.search_pages("hello")
        assert sleeps == [0.0]

    def test_an_exhausted_timeout_budget_raises_timed_out(self):
        def raise_timeout():
            raise httpx.TimeoutException("slow")

        handler, state = self._failing(raise_timeout)
        client, sleeps = self._client(handler, max_retries=3)
        with pytest.raises(WikiJsError, match="timed out"):
            client.search_pages("hello")
        assert state["n"] == 4
        assert len(sleeps) == 3

    def test_a_missing_page_is_not_retried(self):
        handler, state = self._failing(lambda: httpx.Response(404, json={"message": "gone"}))
        client, sleeps = self._client(handler)
        with pytest.raises(WikiJsError, match="404"):
            client.search_pages("hello")
        assert state["n"] == 1
        assert sleeps == []

    @pytest.mark.parametrize("status", [429, 503])
    def test_a_delete_is_retried_only_when_the_server_did_not_process_it(self, status):
        handler, state = self._failing(lambda: httpx.Response(status, text="x"), fail_times=1)
        client, sleeps = self._client(handler)
        client.delete_page("p-1")
        assert state["n"] == 2
        assert len(sleeps) == 1

    @pytest.mark.parametrize("status", [502, 504])
    def test_a_delete_is_not_replayed_after_an_unclear_outcome(self, status):
        # The server may have deleted the page before the proxy gave up; a replay would
        # answer 404 and report a successful delete as an error.
        handler, state = self._failing(lambda: httpx.Response(status, text="x"), fail_times=1)
        client, sleeps = self._client(handler)
        with pytest.raises(WikiJsError, match=str(status)):
            client.delete_page("p-1")
        assert state["n"] == 1
        assert sleeps == []

    def test_a_timeout_on_a_delete_is_not_replayed(self):
        def raise_timeout():
            raise httpx.TimeoutException("slow")

        handler, state = self._failing(raise_timeout, fail_times=1)
        client, sleeps = self._client(handler)
        with pytest.raises(WikiJsError, match="timed out"):
            client.delete_page("p-1")
        assert state["n"] == 1
        assert sleeps == []

    @pytest.mark.parametrize("status", [502, 504])
    def test_a_move_is_not_replayed_after_an_unclear_outcome(self, status):
        handler, state = self._failing(lambda: httpx.Response(status, text="x"), fail_times=1)
        client, _ = self._client(handler)
        with pytest.raises(WikiJsError, match=str(status)):
            client.move_page("p-1", "new/path", "en")
        assert state["n"] == 1

    def test_a_move_is_retried_on_429(self):
        handler, state = self._failing(lambda: httpx.Response(429, text="x"), fail_times=1)
        client, sleeps = self._client(handler)
        client.move_page("p-1", "new/path", "en")
        assert state["n"] == 2
        assert len(sleeps) == 1

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_a_refused_connection_is_retried_for_every_method(self, method):
        # Nothing was sent, so even a POST cannot have been processed.
        def refuse():
            raise httpx.ConnectError("refused")

        handler, state = self._failing(
            refuse, fail_times=1, answer=None if method == "get" else {"page": {"id": "p-1"}}
        )
        client, sleeps = self._client(handler)
        if method == "get":
            client.search_pages("hello")
        else:
            client.create_page(path="x", title="X", content="c", description="d", locale="en",
                               editor="markdown", is_published=False, tags=[])
        assert state["n"] == 2
        assert len(sleeps) == 1


class TestSystemicErrors:
    """What a run must not mistake for one bad page (#44)."""

    def test_a_rejected_login_is_systemic_and_names_the_status(self):
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(401, json={"message": "no"})})
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.status_code == 401
        assert error.value.systemic is True

    def test_a_forbidden_page_is_not_systemic(self):
        # Wiki.js grants read access per group and path, so one page can answer 403
        # while all the others can be read.
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(403, json={"message": "no"})})
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.status_code == 403
        assert error.value.systemic is False

    @pytest.mark.parametrize("status", [429, 502, 503])
    def test_a_status_that_survives_every_retry_is_systemic(self, status):
        # A proxy in front of a stopped container answers 502/503 to every page; one
        # that still fails after the retries is not a blip of one page.
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(status, text="down")}, max_retries=3)
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.status_code == status
        assert error.value.systemic is True

    def test_a_gateway_timeout_that_survives_every_retry_may_concern_one_page(self):
        # A single very large page can time out at the gateway while the rest is fine.
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(504, text="slow")}, max_retries=3)
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.systemic is False

    def test_a_write_that_is_not_replayed_is_not_systemic(self):
        route = f"DELETE /_api/sites/{SITE_ID}/pages/p-1"
        client, _ = make_client({route: httpx.Response(502, text="down")}, max_retries=3)
        with pytest.raises(WikiJsError) as error:
            client.delete_page("p-1")
        assert error.value.systemic is False

    def test_a_connect_timeout_that_survives_every_retry_is_systemic(self):
        # Packets dropped on the way to the wiki: nothing answers, for any page.
        def drop(request):
            raise httpx.ConnectTimeout("no route")

        client = WikiJsClient(
            BASE_URL, "t", transport=httpx.MockTransport(drop), site_id=SITE_ID,
            sleep=lambda _s: None,
        )
        with pytest.raises(WikiJsError, match="timed out") as error:
            client.list_tags()
        assert error.value.systemic is True

    def test_a_server_error_is_not_systemic(self):
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(500, json={"message": "boom"})})
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.status_code == 500
        assert error.value.systemic is False

    def test_an_unreachable_wiki_is_systemic(self):
        def refuse(request):
            raise httpx.ConnectError("refused")

        client = WikiJsClient(
            BASE_URL, "t", transport=httpx.MockTransport(refuse), site_id=SITE_ID,
            sleep=lambda _s: None,
        )
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.systemic is True

    def test_a_timeout_is_not_systemic(self):
        def slow(request):
            raise httpx.TimeoutException("slow")

        client = WikiJsClient(
            BASE_URL, "t", transport=httpx.MockTransport(slow), site_id=SITE_ID,
            sleep=lambda _s: None,
        )
        with pytest.raises(WikiJsError) as error:
            client.list_tags()
        assert error.value.systemic is False


class TestNonJsonResponse:
    """A proxy login or maintenance page answers 200 with HTML, not JSON (#44)."""

    def test_non_json_version_read_raises_with_content_type(self):
        route = f"GET /_api/sites/{SITE_ID}/pages/p-1/history/v-1"
        html = httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})
        client, _ = make_client({route: html})
        with pytest.raises(WikiJsError, match="non-JSON.*text/html"):
            client.get_version("p-1", "v-1")

    def test_non_json_body_raises_with_status_and_content_type(self):
        route = f"GET /_api/sites/{SITE_ID}/tags"
        html = httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})
        client, _ = make_client({route: html})
        with pytest.raises(WikiJsError, match="non-JSON.*200.*text/html"):
            client.list_tags()

    def test_non_json_page_read_raises_with_content_type(self):
        h = path_hash("some/path")
        html = httpx.Response(200, text="<html>maintenance</html>", headers={"content-type": "text/html"})
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{h}": html})
        with pytest.raises(WikiJsError, match="text/html"):
            client.get_page_by_path("some/path", "en")

    def test_missing_content_type_is_reported_as_unknown(self):
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: httpx.Response(200, content=b"not json", headers={})})
        with pytest.raises(WikiJsError, match="content type unknown"):
            client.list_tags()


def _search_result(page_id, path, locale, **extra):
    return {"id": page_id, "path": path, "locale": locale, "title": path.upper(),
            "description": "", "tags": [], "createdAt": "", "updatedAt": "", **extra}


class TestListPages:
    route = f"GET /_api/sites/{SITE_ID}/pages/search"

    def _handler(self, everything, drafts=()):
        """Search mock honouring limit/offset/publishState like the real endpoint."""
        def handler(request):
            params = request.url.params
            pool = [p for p in everything if p["id"] in drafts] if params.get("publishState") == "draft" else everything
            if params.get("locales"):
                pool = [p for p in pool if p["locale"] == params["locales"]]
            offset = int(params.get("offset", 0))
            limit = int(params["limit"])
            return httpx.Response(200, json={"results": pool[offset:offset + limit], "totalHits": len(pool)})
        return handler

    def _pages(self, n, locale="en"):
        return [_search_result(str(i), f"p{i}", locale) for i in range(n)]

    def test_offset_and_limit_are_passed_to_the_server(self):
        client, rec = make_client({self.route: self._handler(self._pages(300))})
        result = client.list_pages(limit=10, offset=150)
        assert [p["id"] for p in result["pages"]] == [str(i) for i in range(150, 160)]
        assert result["total"] == 300
        listing = [r for r in rec.calls(self.route) if "publishState" not in r.url.params]
        assert len(listing) == 1
        assert listing[0].url.params["offset"] == "150"
        assert listing[0].url.params["limit"] == "10"

    def test_limit_above_api_maximum_is_fetched_in_chunks(self):
        client, rec = make_client({self.route: self._handler(self._pages(250))})
        result = client.list_pages(limit=200)
        assert len(result["pages"]) == 200
        listing = [r for r in rec.calls(self.route) if "publishState" not in r.url.params]
        assert [r.url.params["limit"] for r in listing] == ["100", "100"]
        assert [r.url.params["offset"] for r in listing] == ["0", "100"]

    def test_stops_at_end_of_results(self):
        client, _ = make_client({self.route: self._handler(self._pages(3))})
        result = client.list_pages(limit=50, offset=0)
        assert result["total"] == 3
        assert len(result["pages"]) == 3

    def test_locale_filter_is_sent_to_server(self):
        everything = self._pages(2, "en") + [_search_result("d", "d", "de-DE")]
        client, rec = make_client({self.route: self._handler(everything)})
        result = client.list_pages(locale="de-DE")
        assert [p["id"] for p in result["pages"]] == ["d"]
        assert all(r.url.params["locales"] == "de-DE" for r in rec.calls(self.route))

    def test_the_draft_scan_runs_once_per_listing(self):
        client, rec = make_client({self.route: self._handler(self._pages(250), drafts={"1"})})
        client.list_pages(limit=200)
        drafts = [r for r in rec.calls(self.route) if r.url.params.get("publishState") == "draft"]
        # One scan of all drafts, however many chunks the listing itself needed.
        assert [r.url.params["offset"] for r in drafts] == ["0"]

    def test_publish_state_can_be_skipped_to_save_the_draft_scan(self):
        client, rec = make_client({self.route: self._handler(self._pages(3), drafts={"1"})})
        result = client.list_pages(publish_state=False)
        assert [p["id"] for p in result["pages"]] == ["0", "1", "2"]
        assert all("isPublished" not in p for p in result["pages"])
        assert all("publishState" not in r.url.params for r in rec.calls(self.route))

    def test_drafts_are_marked_not_published(self):
        client, _ = make_client({self.route: self._handler(self._pages(3), drafts={"1"})})
        flags = {p["id"]: p["isPublished"] for p in client.list_pages()["pages"]}
        assert flags == {"0": True, "1": False, "2": True}


class TestGetPage:
    def test_get_by_id_requests_content_and_normalizes(self):
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "publishState": "draft",
                "content": "hi", "tags": ["x"], "contentType": "markdown"}
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        result = client.get_page_by_id(PAGE_ID)
        assert rec.calls(f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}")[0].url.params["withContent"] == "true"
        assert result["isPublished"] is False
        assert result["publishState"] == "draft"
        assert result["content"] == "hi"

    def test_published_state_maps_to_is_published_true(self):
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "publishState": "published"}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        assert client.get_page_by_id(PAGE_ID)["isPublished"] is True

    def test_get_by_id_returns_none_on_404(self):
        client, _ = make_client({
            f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": httpx.Response(404, json={"message": "nope"})
        })
        assert client.get_page_by_id(PAGE_ID) is None

    def test_get_by_id_truncates_long_content(self):
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        result = client.get_page_by_id(PAGE_ID)
        assert len(result["content"]) < len(long_content)
        assert "truncated" in result["content"]

    def test_get_by_path_uses_path_hash_with_path_and_locale(self):
        h = path_hash("some/path")
        page = {"id": PAGE_ID, "path": "some/path", "title": "S", "locale": "de-DE"}
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/{h}": page})
        result = client.get_page_by_path("some/path", "de-DE")
        params = rec.calls(f"GET /_api/sites/{SITE_ID}/pages/{h}")[0].url.params
        assert params["path"] == "some/path"
        assert params["locale"] == "de-DE"
        assert params["withContent"] == "true"
        assert result["id"] == PAGE_ID

    def test_get_by_path_returns_none_on_404(self):
        client, _ = make_client()
        assert client.get_page_by_path("missing", "en") is None

    def test_other_errors_are_not_swallowed(self):
        client, _ = make_client({
            f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": httpx.Response(403, json={"message": "forbidden"})
        })
        with pytest.raises(WikiJsError, match="403"):
            client.get_page_by_id(PAGE_ID)


class TestSearchPages:
    def test_passes_query_and_locale_and_maps_total(self):
        payload = {"results": [_search_result("a", "a", "de-DE")], "totalHits": 1}
        client, rec = make_client({f"GET /_api/sites/{SITE_ID}/pages/search": payload})
        result = client.search_pages("query", locale="de-DE")
        params = rec.calls(f"GET /_api/sites/{SITE_ID}/pages/search")[0].url.params
        assert params["query"] == "query"
        assert params["locales"] == "de-DE"
        assert result["totalHits"] == 1
        assert result["results"][0]["id"] == "a"
        assert result["suggestions"] == []


class TestCreatePage:
    def _create(self, client, **overrides):
        kwargs = dict(path="x", title="X", content="c", description="d", locale="en",
                      editor="markdown", is_published=False, tags=["t"])
        kwargs.update(overrides)
        return client.create_page(**kwargs)

    def test_posts_page_input_with_publish_state(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        created = {"ok": True, "message": "ok", "page": {"id": PAGE_ID, "path": "x", "title": "X"}}
        client, rec = make_client({route: created})
        page = self._create(client)
        assert page == {"id": PAGE_ID, "path": "x", "title": "X"}
        assert body_of(rec.calls(route)[0]) == {
            "path": "x", "title": "X", "content": "c", "description": "d",
            "locale": "en", "editor": "markdown", "publishState": "draft", "tags": ["t"],
        }

    def test_published_sends_published(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID, "path": "x", "title": "X"}}})
        self._create(client, is_published=True)
        assert body_of(rec.calls(route)[0])["publishState"] == "published"

    def test_failure_raises_with_server_message(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, _ = make_client({route: httpx.Response(409, json={"message": "path taken"})})
        with pytest.raises(WikiJsError, match="path taken"):
            self._create(client)


class TestUpdatePage:
    route = f"PATCH /_api/sites/{SITE_ID}/pages/{PAGE_ID}"

    def test_sends_only_provided_fields(self):
        client, rec = make_client({self.route: {"ok": True, "message": "saved", "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, content="new content")
        assert body_of(rec.calls(self.route)[0]) == {"content": "new content"}

    def test_is_published_maps_to_publish_state(self):
        client, rec = make_client({self.route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, is_published=True)
        assert body_of(rec.calls(self.route)[0]) == {"publishState": "published"}

    def test_all_fields(self):
        client, rec = make_client({self.route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, content="c", title="t", description="d", tags=["a"])
        assert body_of(rec.calls(self.route)[0]) == {
            "content": "c", "title": "t", "description": "d", "tags": ["a"],
        }

    def test_returns_server_result(self):
        client, _ = make_client({self.route: {"ok": True, "message": "saved", "page": {"id": PAGE_ID}}})
        result = client.update_page(page_id=PAGE_ID, title="t")
        assert result["ok"] is True
        assert result["message"] == "saved"

    def test_failure_raises(self):
        denied = httpx.Response(403, json={"message": "You are not allowed to edit this page."})
        client, _ = make_client({self.route: denied})
        with pytest.raises(WikiJsError, match="not allowed"):
            client.update_page(page_id=PAGE_ID, title="t")

    def test_nothing_to_update_is_rejected_locally(self):
        client, rec = make_client()
        with pytest.raises(WikiJsError, match="Nothing to update"):
            client.update_page(page_id=PAGE_ID)
        assert rec.requests == []


class TestDeletePage:
    route = f"DELETE /_api/sites/{SITE_ID}/pages/{PAGE_ID}"

    def test_delete_handles_204(self):
        client, _ = make_client({self.route: httpx.Response(204)})
        assert client.delete_page(PAGE_ID) == {"ok": True}

    def test_delete_sends_no_json_content_type(self):
        """Wiki.js (Fastify) answers 400 "Body cannot be empty" to a bodyless
        request that declares application/json — found in a live delete."""
        client, rec = make_client({self.route: httpx.Response(204)})
        client.delete_page(PAGE_ID)
        assert "content-type" not in rec.calls(self.route)[0].headers

    def test_requests_with_a_body_are_sent_as_json(self):
        route = f"PATCH /_api/sites/{SITE_ID}/pages/{PAGE_ID}"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, title="t")
        assert rec.calls(route)[0].headers["content-type"] == "application/json"

    def test_delete_failure_raises(self):
        client, _ = make_client({self.route: httpx.Response(403, json={"message": "denied"})})
        with pytest.raises(WikiJsError, match="denied"):
            client.delete_page(PAGE_ID)


class TestMovePage:
    route = f"PUT /_api/sites/{SITE_ID}/pages/{PAGE_ID}/path"

    def test_sends_path_and_locale(self):
        client, rec = make_client({self.route: {"ok": True, "message": "moved", "page": {"id": PAGE_ID}}})
        result = client.move_page(PAGE_ID, "new/path", "de-DE")
        assert body_of(rec.calls(self.route)[0]) == {"path": "new/path", "locale": "de-DE"}
        assert result["ok"] is True

    def test_failure_raises(self):
        client, _ = make_client({self.route: httpx.Response(409, json={"message": "conflict"})})
        with pytest.raises(WikiJsError, match="conflict"):
            client.move_page(PAGE_ID, "new/path", "en")


class TestVersions:
    history = f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}/history"

    def test_list_versions_newest_first(self):
        entries = [
            {"id": "v1", "action": "created", "versionDate": "2026-11-01T10:00:00.000Z"},
            {"id": "v3", "action": "updated", "versionDate": "2026-11-03T10:00:00.000Z"},
            {"id": "v2", "action": "updated", "versionDate": "2026-11-02T10:00:00.000Z"},
        ]
        client, _ = make_client({self.history: entries})
        assert [v["id"] for v in client.list_versions(PAGE_ID)] == ["v3", "v2", "v1"]

    def test_get_version_returns_content_truncated(self):
        long_content = "x" * (CHARACTER_LIMIT + 10)
        route = f"{self.history}/v1"
        client, _ = make_client({route: {"id": "v1", "content": long_content}})
        version = client.get_version(PAGE_ID, "v1")
        assert "truncated" in version["content"]

    def test_get_version_returns_none_on_404(self):
        client, _ = make_client()
        assert client.get_version(PAGE_ID, "missing") is None


class TestRecycleBin:
    def test_list_deleted_passes_locale(self):
        route = f"GET /_api/sites/{SITE_ID}/pages/deleted"
        client, rec = make_client({route: [{"pageId": PAGE_ID, "versionId": "v9", "path": "a"}]})
        result = client.list_deleted("de-DE")
        assert result[0]["versionId"] == "v9"
        assert rec.calls(route)[0].url.params["locale"] == "de-DE"

    def test_restore_page_posts_version_id_only_by_default(self):
        route = f"POST /_api/sites/{SITE_ID}/pages/{PAGE_ID}/restore"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.restore_page(PAGE_ID, "v9")
        assert body_of(rec.calls(route)[0]) == {"versionId": "v9"}

    def test_restore_page_optional_destination(self):
        route = f"POST /_api/sites/{SITE_ID}/pages/{PAGE_ID}/restore"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.restore_page(PAGE_ID, "v9", path="new/path", locale="en", title="T")
        assert body_of(rec.calls(route)[0]) == {
            "versionId": "v9", "path": "new/path", "locale": "en", "title": "T",
        }


class TestReasonAndLinks:
    def test_create_sends_reason_for_change(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID, "path": "x", "title": "X"}}})
        client.create_page(path="x", title="X", content="c", description="d", locale="en",
                           editor="markdown", is_published=False, tags=[], reason="Initial docs")
        assert body_of(rec.calls(route)[0])["reasonForChange"] == "Initial docs"

    def test_create_omits_reason_when_empty(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID, "path": "x", "title": "X"}}})
        client.create_page(path="x", title="X", content="c", description="d", locale="en",
                           editor="markdown", is_published=False, tags=[])
        assert "reasonForChange" not in body_of(rec.calls(route)[0])

    def test_update_sends_reason_for_change(self):
        route = f"PATCH /_api/sites/{SITE_ID}/pages/{PAGE_ID}"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, title="t", reason="Fix typo")
        assert body_of(rec.calls(route)[0]) == {"title": "t", "reasonForChange": "Fix typo"}

    def test_reason_alone_is_not_an_update(self):
        client, rec = make_client()
        with pytest.raises(WikiJsError, match="Nothing to update"):
            client.update_page(page_id=PAGE_ID, reason="why")
        assert rec.requests == []

    def test_move_sends_update_links_only_when_requested(self):
        route = f"PUT /_api/sites/{SITE_ID}/pages/{PAGE_ID}/path"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.move_page(PAGE_ID, "new/path", "en", update_links=True)
        assert body_of(rec.calls(route)[0]) == {"path": "new/path", "locale": "en", "updateLinks": True}


class TestTags:
    def test_list_tags(self):
        route = f"GET /_api/sites/{SITE_ID}/tags"
        client, _ = make_client({route: [{"tag": "sylius", "usageCount": 324}]})
        assert client.list_tags() == [{"tag": "sylius", "usageCount": 324}]


class TestLocaleRelations:
    rel = [{"locale": "en", "path": "mcp/x"}]

    def test_create_sends_locale_relations(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID, "path": "x", "title": "X"}}})
        client.create_page(path="x", title="X", content="c", description="d", locale="de-DE",
                           editor="markdown", is_published=False, tags=[], locale_relations=self.rel)
        assert body_of(rec.calls(route)[0])["localeRelations"] == self.rel

    def test_create_omits_locale_relations_by_default(self):
        route = f"POST /_api/sites/{SITE_ID}/pages"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID, "path": "x", "title": "X"}}})
        client.create_page(path="x", title="X", content="c", description="d", locale="en",
                           editor="markdown", is_published=False, tags=[])
        assert "localeRelations" not in body_of(rec.calls(route)[0])

    def test_update_sends_locale_relations_and_they_count_as_a_change(self):
        route = f"PATCH /_api/sites/{SITE_ID}/pages/{PAGE_ID}"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, locale_relations=self.rel)
        assert body_of(rec.calls(route)[0]) == {"localeRelations": self.rel}

    def test_empty_list_is_sent_to_unlink(self):
        route = f"PATCH /_api/sites/{SITE_ID}/pages/{PAGE_ID}"
        client, rec = make_client({route: {"ok": True, "page": {"id": PAGE_ID}}})
        client.update_page(page_id=PAGE_ID, locale_relations=[])
        assert body_of(rec.calls(route)[0]) == {"localeRelations": []}


class TestRenderPage:
    route = f"POST /_api/sites/{SITE_ID}/pages/{PAGE_ID}/render"

    def test_queues_a_render_without_body(self):
        queued = httpx.Response(202, json={"ok": True, "message": "Page queued for rendering."})
        client, rec = make_client({self.route: queued})
        result = client.render_page(PAGE_ID)
        assert result["ok"] is True
        assert "content-type" not in rec.calls(self.route)[0].headers

    def test_failure_raises(self):
        client, _ = make_client({self.route: httpx.Response(503, json={"message": "Puppeteer extension missing"})})
        with pytest.raises(WikiJsError, match="Puppeteer"):
            client.render_page(PAGE_ID)


class TestTruncationFlags:
    """A cut read is flagged so callers can tell a short page from a truncated
    one, and a full read is never cut — the guard the update path relies on (#40)."""

    def test_truncated_read_by_id_sets_flag_and_original_length(self):
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        result = client.get_page_by_id(PAGE_ID)
        assert result["truncated"] is True
        assert result["originalLength"] == CHARACTER_LIMIT + 500
        assert len(result["content"]) < len(long_content)

    def test_full_read_by_id_is_untruncated_and_unflagged(self):
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        result = client.get_page_by_id(PAGE_ID, full=True)
        assert result["content"] == long_content
        assert not result.get("truncated")

    def test_short_page_is_not_flagged(self):
        page = {"id": PAGE_ID, "path": "a", "title": "A", "locale": "en", "content": "short"}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        result = client.get_page_by_id(PAGE_ID)
        assert "truncated" not in result

    def test_truncated_read_by_path_sets_flags_and_marker(self):
        h = path_hash("some/path")
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "some/path", "title": "S", "locale": "de-DE", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{h}": page})
        result = client.get_page_by_path("some/path", "de-DE")
        assert result["truncated"] is True
        assert result["originalLength"] == CHARACTER_LIMIT + 500
        assert TRUNCATION_MARKER in result["content"]

    def test_full_read_by_path_is_untruncated(self):
        h = path_hash("some/path")
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "some/path", "title": "S", "locale": "en", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{h}": page})
        result = client.get_page_by_path("some/path", "en", full=True)
        assert result["content"] == long_content
        assert not result.get("truncated")

    def test_notice_names_the_exact_path_and_locale_to_re_read(self):
        """DE and EN pages often share a path; a hint without the locale would send
        the caller to the wrong language's page."""
        long_content = "x" * (CHARACTER_LIMIT + 500)
        page = {"id": PAGE_ID, "path": "mcp/big", "title": "A", "locale": "de-DE", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}": page})
        content = client.get_page_by_id(PAGE_ID)["content"]
        assert 'path="mcp/big"' in content
        assert 'locale="de-DE"' in content

    def test_truncated_version_carries_flags_marker_and_a_version_specific_notice(self):
        long_content = "x" * (CHARACTER_LIMIT + 500)
        version = {"id": "v1", "content": long_content}
        client, _ = make_client({f"GET /_api/sites/{SITE_ID}/pages/{PAGE_ID}/history/v1": version})
        result = client.get_version(PAGE_ID, "v1")
        assert result["truncated"] is True
        assert result["originalLength"] == CHARACTER_LIMIT + 500
        assert TRUNCATION_MARKER in result["content"]
        # Re-reading the current page would not give this version: the notice says so.
        assert "full=true" not in result["content"]
        assert "Wiki.js UI" in result["content"]
