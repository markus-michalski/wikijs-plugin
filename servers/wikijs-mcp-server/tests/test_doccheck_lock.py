"""Only one run at a time: two would overwrite each other's saved answers."""

from __future__ import annotations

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
