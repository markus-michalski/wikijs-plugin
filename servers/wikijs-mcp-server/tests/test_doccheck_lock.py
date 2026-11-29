"""Only one run at a time: two would overwrite each other's saved answers."""

from __future__ import annotations

import contextlib
import errno
import subprocess
import sys
from pathlib import Path

import pytest
from doccheck import lock

SERVER = Path(__file__).resolve().parents[1]
HOLDER = """
import sys, time
sys.path.insert(0, {server!r})
from pathlib import Path
from doccheck import lock
with lock.single_run(Path({file!r})):
    print("held", flush=True)
    time.sleep(60)
"""


def test_a_second_holder_is_refused(tmp_path):
    file = tmp_path / "reports" / "run.lock"

    with lock.single_run(file):
        with pytest.raises(lock.RunActive, match="another doc-check run"):
            with lock.single_run(file):
                pytest.fail("two holders")


def test_the_lock_is_free_again_after_the_run(tmp_path):
    file = tmp_path / "run.lock"

    with pytest.raises(KeyboardInterrupt):
        with lock.single_run(file):
            raise KeyboardInterrupt
    with lock.single_run(file):
        pass


@pytest.mark.parametrize("outcome", [None, KeyboardInterrupt], ids=["done", "interrupted"])
def test_the_lock_is_released_explicitly(tmp_path, monkeypatch, outcome):
    """Closing the file would release it too, but Windows does not say how soon."""
    released, real = [], lock._unlock
    monkeypatch.setattr(lock, "_unlock", lambda descriptor: released.append(descriptor) or real(descriptor))

    with contextlib.suppress(KeyboardInterrupt):
        with lock.single_run(tmp_path / "run.lock"):
            assert released == []
            if outcome:
                raise outcome

    assert len(released) == 1


@pytest.mark.parametrize("code", [errno.EACCES, errno.EAGAIN, errno.EDEADLK], ids=["access", "again", "deadlock"])
def test_a_busy_lock_means_another_run(tmp_path, monkeypatch, code):
    def busy(_descriptor):
        raise OSError(code, "busy")

    monkeypatch.setattr(lock, "_lock", busy)

    with pytest.raises(lock.RunActive):
        with lock.single_run(tmp_path / "run.lock"):
            pytest.fail("not locked")


@pytest.mark.parametrize("code", [errno.ENOLCK, errno.ENOTSUP], ids=["no-locks", "unsupported"])
def test_a_file_system_without_locks_is_named_as_such(tmp_path, monkeypatch, code):
    def unsupported(_descriptor):
        raise OSError(code, "locking unavailable")

    monkeypatch.setattr(lock, "_lock", unsupported)

    with pytest.raises(lock.LockFailed, match="cannot lock .*locking unavailable"):
        with lock.single_run(tmp_path / "run.lock"):
            pytest.fail("not locked")


def test_a_folder_that_cannot_hold_the_lock_is_named_as_such(tmp_path):
    (tmp_path / "reports").write_text("a file, not a folder", encoding="utf-8")

    with pytest.raises(lock.LockFailed, match="cannot lock"):
        with lock.single_run(tmp_path / "reports" / "run.lock"):
            pytest.fail("not locked")


def test_errors_of_the_run_itself_pass_through(tmp_path):
    with pytest.raises(OSError, match="disk full"):
        with lock.single_run(tmp_path / "run.lock"):
            raise OSError("disk full")


def test_a_killed_run_leaves_no_stale_lock(tmp_path):
    file = tmp_path / "run.lock"
    script = HOLDER.format(server=str(SERVER), file=str(file))
    holder = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(lock.RunActive):
            with lock.single_run(file):
                pytest.fail("held by another process")
    finally:
        holder.kill()
        holder.wait(timeout=30)

    with lock.single_run(file):
        pass
