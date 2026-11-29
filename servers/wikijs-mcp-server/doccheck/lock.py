"""One run at a time: parallel runs would overwrite each other's saved answers.

The lock belongs to the open file, so the system releases it however the run ends. A
killed run leaves a file behind, but no lock.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    def _lock(descriptor: int) -> None:
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)  # from the start of the file

else:
    import fcntl

    def _lock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


class RunActive(RuntimeError):
    """Another run holds the lock."""


@contextmanager
def single_run(file: Path) -> Iterator[None]:
    file.parent.mkdir(parents=True, exist_ok=True)
    # Appending never truncates, so opening cannot disturb the holder. Nothing is ever written.
    with file.open("a", encoding="utf-8") as handle:
        try:
            _lock(handle.fileno())
        except OSError as error:
            raise RunActive(f"another doc-check run is active (lock: {file}); wait until it has ended") from error
        yield
