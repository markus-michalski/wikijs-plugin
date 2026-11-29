"""One run at a time: parallel runs would overwrite each other's saved answers.

The lock belongs to the open file, so the system releases it however the run ends. A
killed run leaves a file behind, but no lock.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    # msvcrt locks from the current position, so both calls start at the beginning.
    def _lock(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)

    def _unlock(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


_HELD_ELSEWHERE = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}


class RunActive(RuntimeError):
    """Another run holds the lock."""


class LockFailed(RuntimeError):
    """The lock cannot be taken at all, whether or not another run exists."""


@contextmanager
def single_run(file: Path) -> Iterator[None]:
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        # Appending never truncates, so opening cannot disturb the holder. Nothing is written.
        handle = file.open("a", encoding="utf-8")
    except OSError as error:
        raise LockFailed(f"cannot lock {file}: {error}") from error
    with handle:
        try:
            _lock(handle.fileno())
        except OSError as error:
            if error.errno in _HELD_ELSEWHERE:
                raise RunActive(f"another doc-check run is active (lock: {file}); wait until it has ended") from error
            raise LockFailed(f"cannot lock {file}: {error}") from error
        try:
            yield
        finally:
            # Explicit, because Windows does not say how soon closing releases a lock.
            with contextlib.suppress(OSError):
                _unlock(handle.fileno())
