"""Local checkouts of the documented projects and the commit their pages are checked against."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

_RELEASE_TAG = re.compile(r"^v?\d+(\.\d+)*$")
_GIT_TIMEOUT = 300


class ProjectError(RuntimeError):
    """A checkout cannot be used."""


class Target(NamedTuple):
    name: str
    sha: str
    note: str


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 1, "", str(error))


def discover(root: Path) -> dict[str, Path]:
    """Checkouts below `root`, by directory name and by the name of their origin repository.

    Page history stores the repository name, which can differ from the directory. A
    directory name wins over a remote name; a remote name claimed twice is left out.
    """
    directories: dict[str, Path] = {}
    remotes: dict[str, list[Path]] = {}
    if not root.is_dir():
        return directories
    for child in sorted(root.iterdir()):
        if not (child / ".git").exists():
            continue
        directories[child.name] = child
        url = git(child, "config", "--get", "remote.origin.url").stdout.strip()
        name = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git")
        if name:
            remotes.setdefault(name, []).append(child)
    for name, paths in remotes.items():
        if len(paths) == 1:
            directories.setdefault(name, paths[0])
    return directories


def resolve_commit(repo: Path, ref: str) -> str | None:
    if not ref or ref.startswith("-"):
        return None
    done = git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return done.stdout.strip() if done.returncode == 0 else None


def fetch(repo: Path) -> str:
    """Refresh remote branches and tags; returns a note when that was not possible."""
    if not git(repo, "config", "--get", "remote.origin.url").stdout.strip():
        return ""
    done = git(repo, "fetch", "--quiet", "--tags", "origin")
    return "" if done.returncode == 0 else "git fetch failed, local state used"


def select_target(repo: Path, known_refs: Iterable[str]) -> Target:
    """The latest release, unless pages already describe something newer.

    `known_refs` are the commits pages were written or verified at. A target that does
    not contain all of them would report newer documentation as wrong.
    """
    known = [sha for ref in known_refs if (sha := resolve_commit(repo, ref))]

    def contains_all(commit: str) -> bool:
        return all(git(repo, "merge-base", "--is-ancestor", sha, commit).returncode == 0 for sha in known)

    tags = git(repo, "tag", "--list", "--sort=-v:refname").stdout.split()
    release = next((tag for tag in tags if _RELEASE_TAG.match(tag)), None)
    candidates = [release] if release else []
    candidates += ["origin/HEAD", "HEAD"]
    for name in candidates:
        sha = resolve_commit(repo, name)
        if sha and contains_all(sha):
            newer = release and name != release
            note = f"pages are newer than the latest release {release}" if newer else ""
            return Target(name, sha, note)
    head = resolve_commit(repo, "HEAD")
    if head is None:
        raise ProjectError(f"{repo} has no commit")
    return Target("HEAD", head, "some page commits are not contained in this checkout's branch")


def clone_at(repo: Path, sha: str, destination: Path) -> None:
    """A fresh clone at `sha`, so uncommitted work never takes part in a check."""
    try:
        done = subprocess.run(
            ["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo), str(destination)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProjectError(f"clone of {repo} failed: {error}") from error
    if done.returncode != 0:
        raise ProjectError(f"clone of {repo} failed: {done.stderr.strip()}")
    checkout = git(destination, "checkout", "--quiet", "--detach", sha)
    if checkout.returncode != 0:
        raise ProjectError(f"checkout of {sha} failed: {checkout.stderr.strip()}")
