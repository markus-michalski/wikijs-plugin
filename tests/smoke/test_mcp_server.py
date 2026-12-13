"""Smoke: the MCP server registers exactly the tools it defines.

The expected tool set is not hardcoded here, so it cannot go stale. It is derived
from a single source of truth, the @mcp.tool()-decorated functions in server.py,
and cross-checked against what the server actually registers at runtime. A tool
added to or removed from server.py needs no edit here; a tool that is defined but
fails to register (or a registration with no matching definition) fails the test.
"""
from __future__ import annotations

import ast
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = ROOT / "servers" / "wikijs-mcp-server"
SERVER_PY = SERVER_DIR / "server.py"


def _mcp_tool_functions() -> set[str]:
    """Names of every function decorated with @_tool(...) in server.py.

    This is the single source of truth for the expected tool set. It is parsed
    statically, so it needs no credentials and no import. `_tool` registers
    through mcp.tool() and passes anticipated errors on as ToolError; a tool is
    never registered with a bare @mcp.tool (see the next test). No tool is given
    a name= argument, so each registers under its function name.
    """
    tree = ast.parse(SERVER_PY.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Name) and target.id == "_tool":
                names.add(node.name)
    return names


def _registered_tool_names(monkeypatch) -> set[str]:
    """Tools the server actually registers, imported without credentials.

    Deletes any local WIKIJS_API_URL/TOKEN first: import must succeed without
    them, since the client is built lazily on first tool call (server._get_client
    / tools/config.py).
    """
    monkeypatch.delenv("WIKIJS_API_URL", raising=False)
    monkeypatch.delenv("WIKIJS_API_TOKEN", raising=False)
    sys.path.insert(0, str(SERVER_DIR))
    sys.modules.pop("server", None)

    import server

    return {tool.name for tool in asyncio.run(server.mcp.list_tools())}


def test_server_file_exists():
    assert SERVER_PY.exists(), f"server.py not found: {SERVER_PY}"


def test_server_is_valid_python():
    ast.parse(SERVER_PY.read_text(encoding="utf-8"))


def test_at_least_one_tool_is_defined():
    """Guards the deriver itself: if the AST walk stopped matching @mcp.tool()
    (e.g. the decorator was renamed), the expected set would silently go empty and
    the comparison below would pass vacuously."""
    assert _mcp_tool_functions(), "no @mcp.tool() functions found in server.py"


def test_no_tool_is_registered_with_a_bare_mcp_tool_decorator():
    """A bare @mcp.tool shows the caller only "Error executing tool <name>" for every
    ValueError and WikiJsError the handler raises. Tools register through @_tool."""
    tree = ast.parse(SERVER_PY.read_text(encoding="utf-8"))
    bare = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Attribute) and target.attr == "tool":
                bare.append(node.name)
    assert not bare, f"use @_tool(...) instead of @mcp.tool(...): {bare}"


def test_registered_tools_match_the_defined_tools(monkeypatch):
    """The runtime-registered tool set equals the @_tool() functions in
    server.py — complete and derived from one source, not a hand-maintained list.

    Doubles as a regression guard against an import that would only fail at
    mcp.run() time (e.g. a removed SDK symbol): import must succeed without
    credentials (see _registered_tool_names).
    """
    defined = _mcp_tool_functions()
    registered = _registered_tool_names(monkeypatch)

    assert registered == defined, (
        "registered tools differ from the @mcp.tool() functions in server.py: "
        f"only defined={sorted(defined - registered)}, "
        f"only registered={sorted(registered - defined)}"
    )
