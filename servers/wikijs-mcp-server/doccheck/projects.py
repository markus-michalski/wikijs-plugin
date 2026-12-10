"""Local checkouts of the documented projects and the commit their pages are checked against."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Mapping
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
    markable: bool = True  # pages passing against it may be recorded as verified


def _run_git(command: list[str], env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """git without any chance to wait for input."""
    return subprocess.run(
        ["git", *command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        env={**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0"},
        timeout=_GIT_TIMEOUT,
    )


def git(repo: Path, *args: str, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return _run_git(["-C", str(repo), *args], env)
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
    # A configured ssh (plink, a wrapper, special keys) stays as it is: its options are unknown,
    # and GIT_SSH_COMMAND would override it. Only the plain default is kept from prompting.
    custom = any(os.environ.get(name) for name in ("GIT_SSH_COMMAND", "GIT_SSH", "GIT_SSH_VARIANT"))
    custom = custom or bool(git(repo, "config", "--get", "core.sshCommand").stdout.strip())
    batch = {} if custom else {"GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
    done = git(repo, "fetch", "--quiet", "--tags", "origin", env=batch)
    return "" if done.returncode == 0 else "git fetch failed, local state used"


def _version(tag: str) -> list[int]:
    return [int(part) for part in tag.removeprefix("v").split(".")]


def _latest_release(repo: Path) -> str | None:
    tags = [tag for tag in git(repo, "tag", "--list").stdout.split() if _RELEASE_TAG.match(tag)]
    return max(tags, key=_version, default=None)


def _branch_candidates(repo: Path) -> list[str]:
    """The default branch: as the remote has it, then the checkout if it is on that branch."""
    default = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD").stdout.strip()
    names = [default.removeprefix("origin/")] if default else ["main", "master"]
    candidates = [default] if default else [f"origin/{name}" for name in names]
    if git(repo, "branch", "--show-current").stdout.strip() in names:
        candidates.append("HEAD")
    return candidates


def select_target(repo: Path, known_refs: Iterable[str]) -> Target:
    """The latest release, unless pages already describe something newer.

    `known_refs` are the commits pages were written or verified at. A target that does
    not contain all of them would report newer documentation as wrong. If neither the
    release nor the default branch contains them, the checked out commit is used, but
    nothing checked against it counts as verified.
    """
    known = [sha for ref in known_refs if (sha := resolve_commit(repo, ref))]

    def contains_all(commit: str) -> bool:
        return all(git(repo, "merge-base", "--is-ancestor", sha, commit).returncode == 0 for sha in known)

    release = _latest_release(repo)
    candidates = [release] if release else []
    for name in candidates + _branch_candidates(repo):
        sha = resolve_commit(repo, name)
        if sha and contains_all(sha):
            newer = release and name != release
            note = f"pages are newer than the latest release {release}" if newer else ""
            return Target(name, sha, note)
    head = resolve_commit(repo, "HEAD")
    if head is None:
        raise ProjectError(f"{repo} has no commit")
    note = "neither release nor default branch holds all page commits: checked, but not recorded as verified"
    return Target("HEAD", head, note, markable=False)


def clone_at(repo: Path, sha: str, destination: Path) -> None:
    """A fresh clone at `sha`, so uncommitted work never takes part in a check."""
    try:
        done = _run_git([
            "clone", "--quiet", "--no-hardlinks", "--no-checkout",
            "--config", "core.symlinks=false",  # links become plain files, nothing points outside
            str(repo), str(destination),
        ])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProjectError(f"clone of {repo} failed: {error}") from error
    if done.returncode != 0:
        raise ProjectError(f"clone of {repo} failed: {done.stderr.strip()}")
    checkout = git(destination, "checkout", "--quiet", "--detach", sha)
    if checkout.returncode != 0:
        raise ProjectError(f"checkout of {sha} failed: {checkout.stderr.strip()}")
