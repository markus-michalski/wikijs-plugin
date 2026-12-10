"""One locked-down `claude -p` call that answers with structured data.

The call can read files below its working directory and nothing else: no shell, no
writes, no MCP servers, no plugins, hooks or CLAUDE.md files. It uses the logged-in
Claude account.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
_FLAGS = (
    "--model", "--effort", "--output-format", "--json-schema", "--safe-mode", "--restricted",
    "--strict-mcp-config", "--no-session-persistence", "--permission-mode", "--tools", "--setting-sources",
)  # fmt: skip
_KEPT_CLAUDE_VARIABLES = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"}
_DROPPED_PREFIXES = ("ANTHROPIC_", "WIKIJS_")
_CMD_LINE_LIMIT = 8000


class ClaudeFailed(RuntimeError):
    """The call produced no usable answer."""


class Reply(dict[str, Any]):
    """The structured answer, plus the models that produced it."""

    def __init__(self, answer: Mapping[str, Any], models: list[str]) -> None:
        super().__init__(answer)
        self.models = models


@dataclass(frozen=True)
class Settings:
    """Opus at high effort: a verdict needs a strong model, but Fable at max effort uses up
    the subscription limit before a single project is through."""

    model: str = "opus"
    effort: str = "high"
    timeout: int = 7200


def build_command(executable: str, schema: dict[str, Any], settings: Settings) -> list[str]:
    return [
        executable,
        "-p",
        "--model", settings.model,
        "--effort", settings.effort,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--safe-mode",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--setting-sources", "",
        "--permission-mode", "dontAsk",
        "--tools", "Read,Grep,Glob",
    ]  # fmt: skip


def clean_env(env: Mapping[str, str]) -> dict[str, str]:
    """Without the variables of a surrounding session, the wiki access or any API setting,
    which would bill an API or swap the model instead of using the subscription."""
    return {
        name: value
        for name, value in env.items()
        if not name.upper().startswith(_DROPPED_PREFIXES)
        and (not name.upper().startswith("CLAUDE") or name.upper() in _KEPT_CLAUDE_VARIABLES)
    }


def find_executable() -> str:
    """On Windows the native binary comes first: a .cmd shim cannot take long arguments."""
    names = ("claude.exe", "claude") if sys.platform == "win32" else ("claude",)
    for name in names:
        if found := shutil.which(name):
            return found
    raise ClaudeFailed("claude executable not found")


def preflight(executable: str | None = None, run: Any = subprocess.run) -> None:
    """Fail before any work when the installed Claude Code cannot do a locked-down call."""
    executable = executable or find_executable()
    try:
        done = run(
            [executable, "--help"],
            env=clean_env(os.environ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClaudeFailed(f"claude did not start: {error}") from error
    missing = [flag for flag in _FLAGS if flag not in done.stdout]
    if done.returncode != 0 or missing:
        raise ClaudeFailed(f"this Claude Code version lacks {', '.join(missing) or 'a working --help'}; update it")


def ask(
    prompt: str,
    schema: dict[str, Any],
    cwd: Path,
    settings: Settings,
    run: Any = subprocess.run,
    executable: str | None = None,
) -> Reply:
    executable = executable or find_executable()
    command = build_command(executable, schema, settings)
    if sys.platform == "win32" and executable.lower().endswith((".cmd", ".bat")):
        if len(subprocess.list2cmdline(command)) > _CMD_LINE_LIMIT:
            raise ClaudeFailed(f"{executable} cannot take this long command; install the native Claude Code")
    try:
        done = run(
            command,
            cwd=cwd,
            input=prompt,
            env=clean_env(os.environ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClaudeFailed(f"claude did not finish: {error}") from error
    try:
        answer = json.loads(done.stdout)
    except json.JSONDecodeError:
        answer = None
    if done.returncode != 0 or not isinstance(answer, dict) or answer.get("is_error"):
        detail = (answer or {}).get("result") if isinstance(answer, dict) else None
        reason = str(detail or done.stderr or done.stdout).strip()
        raise ClaudeFailed(f"claude failed (exit {done.returncode}): {reason[:500]}")
    structured = answer.get("structured_output")
    if not isinstance(structured, dict):
        raise ClaudeFailed("claude answered without structured output")
    return Reply(structured, sorted(answer.get("modelUsage") or {}))
