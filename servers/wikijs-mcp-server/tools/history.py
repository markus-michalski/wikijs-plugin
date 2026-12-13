"""Page-history logging and retrieval (Phase 2: source-ref tracking).

A logged source_ref means "the page was written at this commit". Only rows with
verified = 1 mean "the page was checked against the code at this commit" (see
mark_verified), and only those serve as the baseline for diff-based updates.
"""
from __future__ import annotations

from typing import Any

from .db import db_connection
from .validation import is_source_ref, is_source_repo, validate_source_ref, validate_source_repo


def log_page_change(
    *,
    page_path: str,
    locale: str,
    source_repo: str = "",
    source_ref: str = "",
    summary: str = "",
    verified: bool = False,
    page_updated_at: str = "",
) -> None:
    """Record one wikijs_create_page/update_page call in page_history."""
    source_repo = validate_source_repo(source_repo)
    source_ref = validate_source_ref(source_ref)
    with db_connection() as conn:
        with conn:
            conn.execute(
                """INSERT INTO page_history
                       (page_path, locale, source_repo, source_ref, summary, verified, page_updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (page_path, locale, source_repo, source_ref, summary, int(verified), page_updated_at),
            )


def require_verification_fields(
    source_repo: str, source_ref: str, page_updated_at: str
) -> tuple[str, str, str]:
    """The three required values of a verification marker, stripped, or a ValueError."""
    source_repo = source_repo.strip()
    source_ref = source_ref.strip()
    page_updated_at = page_updated_at.strip()
    if not source_repo:
        raise ValueError("source_repo is required to mark a page as verified")
    if not source_ref:
        raise ValueError("source_ref is required to mark a page as verified")
    if not page_updated_at:
        raise ValueError("page_updated_at is required to mark a page as verified")
    return source_repo, source_ref, page_updated_at


def mark_verified(
    *,
    page_path: str,
    locale: str,
    source_repo: str,
    source_ref: str,
    page_updated_at: str,
    summary: str = "",
) -> None:
    """Record that a page was checked against the source at source_ref.

    Callers set this only after the claim check passed for that page and ref.
    Repo, ref and the page's Wiki.js updatedAt are required: without a ref the
    marker cannot serve as a diff baseline, and without updatedAt a later edit
    made outside the gated flow could not be told apart from the checked text.
    Values are stored stripped, since a trailing newline copied from
    `git rev-parse HEAD` would break `git diff {ref}..HEAD`.
    """
    source_repo, source_ref, page_updated_at = require_verification_fields(
        source_repo, source_ref, page_updated_at
    )
    log_page_change(
        page_path=page_path, locale=locale, source_repo=source_repo,
        source_ref=source_ref, summary=summary, verified=True, page_updated_at=page_updated_at,
    )


_FINDING_SUMMARY = "doc-check: finding after verification"


def _checked(row: Any) -> dict[str, Any]:
    """A stored row with repo and ref blanked where they break the input rules.

    Older versions stored any text, and these values end up in command lines.
    """
    entry = dict(row)
    if not is_source_repo(entry["source_repo"]):
        entry["source_repo"] = ""
    if not is_source_ref(entry["source_ref"]):
        entry["source_ref"] = ""
    return entry


def flag_finding(
    *, page_path: str, locale: str, source_repo: str, source_ref: str, page_updated_at: str
) -> None:
    """Record that a later check found a deviation; the older verified ref no longer holds."""
    log_page_change(
        page_path=page_path, locale=locale, source_repo=source_repo, source_ref=source_ref,
        summary=_FINDING_SUMMARY, page_updated_at=page_updated_at,
    )


def flagged_pages() -> set[tuple[str, str]]:
    """(page, locale) pairs with a finding newer than their newest verification."""
    query = """
        SELECT page_path, locale
        FROM page_history
        GROUP BY page_path, locale
        HAVING MAX(CASE WHEN summary = ? THEN id ELSE 0 END) > MAX(CASE WHEN verified = 1 THEN id ELSE 0 END)
    """
    with db_connection() as conn:
        rows = conn.execute(query, (_FINDING_SUMMARY,)).fetchall()
    return {(row["page_path"], row["locale"]) for row in rows}


def get_verified_refs(
    *, page_path: str | None = None, locale: str | None = None
) -> list[dict[str, Any]]:
    """Newest verified ref per (page, locale), ordered by path and locale.

    Later unverified writes do not hide an older verified ref: the verified
    ref is the last point at which the page was checked against the code.
    A later finding (see flag_finding) does withdraw it.
    """
    query = """
        SELECT page_path, locale, source_repo, source_ref, page_updated_at, changed_at AS verified_at
        FROM page_history
        WHERE verified = 1
          AND id = (
              SELECT MAX(h.id) FROM page_history h
              WHERE h.page_path = page_history.page_path
                AND h.locale = page_history.locale
                AND h.verified = 1
          )
          AND NOT EXISTS (
              SELECT 1 FROM page_history f
              WHERE f.page_path = page_history.page_path
                AND f.locale = page_history.locale
                AND f.summary = ?
                AND f.id > page_history.id
          )
    """
    params: list[Any] = [_FINDING_SUMMARY]
    if page_path is not None:
        query += " AND page_path = ?"
        params.append(page_path)
    if locale is not None:
        query += " AND locale = ?"
        params.append(locale)
    query += " ORDER BY page_path, locale"

    with db_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [entry for row in rows if (entry := _checked(row))["source_repo"] and entry["source_ref"]]


def latest_sources() -> dict[tuple[str, str], dict[str, Any]]:
    """Newest entry naming a usable source repo, per (page, locale), verified or not.

    Findings are left out: their ref is what was checked, not what the page was written at.
    """
    query = """
        SELECT page_path, locale, source_repo, source_ref
        FROM page_history
        WHERE source_repo != '' AND summary != ?
        ORDER BY id
    """
    with db_connection() as conn:
        rows = conn.execute(query, (_FINDING_SUMMARY,)).fetchall()
    # Oldest first, so the newest usable entry of a page wins.
    return {(row["page_path"], row["locale"]): entry for row in rows if (entry := _checked(row))["source_repo"]}


def latest_id() -> int:
    """Id of the newest history entry: a point in time to compare later entries with."""
    with db_connection() as conn:
        row = conn.execute("SELECT MAX(id) AS id FROM page_history").fetchone()
    return int(row["id"] or 0)


def newest_verified_ids() -> dict[tuple[str, str], int]:
    """Id of the newest verification per (page, locale), withdrawn ones included."""
    query = "SELECT page_path, locale, MAX(id) AS id FROM page_history WHERE verified = 1 GROUP BY page_path, locale"
    with db_connection() as conn:
        rows = conn.execute(query).fetchall()
    return {(row["page_path"], row["locale"]): int(row["id"]) for row in rows}


def current_sources() -> dict[tuple[str, str], set[str]]:
    """Source repos named since the newest verification, per (page, locale).

    A page that was never verified lists every repo ever named, so that verifying
    it with the right one settles an entry made by mistake.
    """
    query = """
        SELECT DISTINCT page_path, locale, source_repo
        FROM page_history
        WHERE source_repo != ''
          AND id >= (
              SELECT COALESCE(MAX(v.id), 0) FROM page_history v
              WHERE v.page_path = page_history.page_path
                AND v.locale = page_history.locale
                AND v.verified = 1
          )
    """
    with db_connection() as conn:
        rows = conn.execute(query).fetchall()
    found: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        if not is_source_repo(row["source_repo"]):
            continue
        found.setdefault((row["page_path"], row["locale"]), set()).add(row["source_repo"])
    return found


def get_page_history(
    page_path: str, *, locale: str | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    """Return past changes for a page, newest first."""
    query = (
        "SELECT id, page_path, locale, changed_at, source_repo, source_ref, summary, verified, page_updated_at "
        "FROM page_history WHERE page_path = ?"
    )
    params: list[Any] = [page_path]
    if locale is not None:
        query += " AND locale = ?"
        params.append(locale)
    query += " ORDER BY changed_at DESC, id DESC LIMIT ?"
    params.append(limit)

    with db_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_checked(row) for row in rows]
