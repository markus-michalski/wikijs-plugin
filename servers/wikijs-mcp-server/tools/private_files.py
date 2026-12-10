"""Keep the plugin's local files readable by their owner only.

A no-op in effect on Windows, where the user profile already restricts access. A file
system that refuses the change (some network mounts) must not stop the plugin.
"""
from __future__ import annotations

import contextlib
from pathlib import Path


def make_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)


def make_private_file(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.chmod(0o600)
