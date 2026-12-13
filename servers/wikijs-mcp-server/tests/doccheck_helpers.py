"""Shared helpers for the doccheck tests: throwaway git repos and a fake wiki."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tools import history

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
             "-c", "tag.gpgsign=false"]
STAMP = "2026-01-01T00:00:00Z"


def verified_once(path: str, locale: str, repo: str, ref: str) -> None:
    """A page that was verified before and then withdrawn: it is due, and a run may mark it."""
    page = {"page_path": path, "locale": locale, "source_repo": repo, "source_ref": ref, "page_updated_at": STAMP}
    history.mark_verified(**page)
    history.flag_finding(**page)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *_IDENTITY, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def make_repo(root: Path, name: str) -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "src/app.txt", "one")
    return repo


def commit(repo: Path, file: str, content: str) -> str:
    target = repo / file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"change {file}")
    return git(repo, "rev-parse", "HEAD")


def failing_client(*, status: int | None = None, error: Exception | None = None) -> Any:
    """A real WikiJsClient whose every request fails the given way, retries included.

    The errors it raises are the ones the client builds itself, so a test sees what a run
    sees (which failure counts as one that hits every page) instead of a hand-made flag.
    """
    import httpx
    from tools.client import WikiJsClient

    def handler(request: httpx.Request) -> httpx.Response:
        if error is not None:
            raise error
        return httpx.Response(status or 500, text="down")

    return WikiJsClient(
        "https://wiki.example.com", "token", transport=httpx.MockTransport(handler),
        site_id="40a75b1e-4ef8-44fe-9d65-92d7b0e243df", sleep=lambda _seconds: None,
    )


class FakeWiki:
    """Stands in for WikiJsClient: pages keyed by (path, locale)."""

    def __init__(self, pages: dict[tuple[str, str], str] | None = None) -> None:
        self.pages = {
            key: {"updatedAt": STAMP, "content": content}
            for key, content in (pages or {}).items()
        }

    def touch(self, path: str, locale: str, updated_at: str) -> None:
        self.pages[(path, locale)]["updatedAt"] = updated_at

    def _page(self, key: tuple[str, str]) -> dict[str, Any]:
        path, locale = key
        return {"id": "a" * 32, "path": path, "locale": locale, "title": path, **self.pages[key]}

    def list_pages(
        self, locale: str | None = None, limit: int = 100, offset: int = 0, publish_state: bool = True
    ) -> dict[str, Any]:
        keys = sorted(self.pages)
        return {"pages": [self._page(k) for k in keys[offset:offset + limit]], "total": len(keys)}

    def get_page_by_path(self, path: str, locale: str = "en", *, full: bool = False) -> dict[str, Any] | None:
        return self._page((path, locale)) if (path, locale) in self.pages else None

    def active_locales(self) -> list[str]:
        # A wiki that does not report its locales: a miss stays a plain "Page not found".
        return []
