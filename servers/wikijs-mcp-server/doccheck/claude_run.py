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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_KEPT_CLAUDE_VARIABLES = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
_DROPPED_VARIABLES = {"ANTHROPIC_API_KEY", "WIKIJS_API_TOKEN", "WIKIJS_API_URL", "WIKIJS_SITE_ID"}


class ClaudeFailed(RuntimeError):
    """The call produced no usable answer."""


@dataclass(frozen=True)
class Settings:
    model: str = "opus"
    effort: str = "high"
    timeout: int = 3600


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
        "--permission-mode", "dontAsk",
        "--tools", "Read,Grep,Glob",
    ]  # fmt: skip


def clean_env(env: Mapping[str, str]) -> dict[str, str]:
    """Without the variables of a surrounding session, the wiki token or an API key,
    which would bill the API instead of using the subscription."""
    return {
        name: value
        for name, value in env.items()
        if name not in _DROPPED_VARIABLES and (not name.startswith("CLAUDE") or name in _KEPT_CLAUDE_VARIABLES)
    }


def ask(
    prompt: str,
    schema: dict[str, Any],
    cwd: Path,
    settings: Settings,
    run: Any = subprocess.run,
    executable: str | None = None,
) -> dict[str, Any]:
    executable = executable or shutil.which("claude")
    if executable is None:
        raise ClaudeFailed("claude executable not found")
    try:
        done = run(
            build_command(executable, schema, settings),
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
    return structured
