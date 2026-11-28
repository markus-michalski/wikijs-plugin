"""What earlier runs already checked, so that a new run continues instead of starting over.

One record per batch: what it was checked with, the revision of every page at that time
and the answers received so far.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

FILE_NAME = "state.json"


def _read(file: Path) -> dict[str, Any]:
    if not file.exists():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError as error:
        raise RuntimeError(f"{file} is unreadable ({error}); delete it to start all checks over") from error
    return data


def load(file: Path, repo: str) -> list[dict[str, Any]]:
    return list(_read(file).get(repo, []))


def save(file: Path, repo: str, records: list[dict[str, Any]]) -> None:
    """Replaces the records of one project; the file is swapped in whole."""
    data = _read(file)
    data[repo] = records
    file.parent.mkdir(parents=True, exist_ok=True)
    draft = file.with_suffix(".tmp")
    draft.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(draft, file)
