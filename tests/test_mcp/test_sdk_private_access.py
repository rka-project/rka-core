"""RKA code reaches the MCP SDK through its public API only (#242).

A major SDK release is free to rename or remove anything private, and 2.x did
(``FastMCP._mcp_server`` became ``MCPServer._lowlevel_server``; the lowlevel
``request_handlers`` dict went away). Since the 2.x migration Core uses no
private SDK attribute. If one ever becomes unavoidable, it goes in
``rka/mcp/sdk_compat.py``, whose docstring lists each use and why, and every
caller goes through that module; that file is the only one this scan skips.

The scan parses every Python file under rka/, scripts/, tests/, plugin/ and
eval-harness/ (no type inference, syntax only) and fails on:

* ``x._name``, ``getattr(x, "_name")`` (also ``setattr``/``hasattr``/
  ``delattr``), ``operator.attrgetter("a._name")``, ``vars(x)["_name"]`` and
  ``x.__dict__["_name"]``, where ``_name`` is a *flagged* name: a private name
  the installed SDK defines that RKA code does not define itself, or one of
  the SDK's well-known private attributes (``KNOWN_SDK_PRIVATE``);
* ``x._name`` for any private name the SDK defines, including names RKA also
  defines, when ``x`` is syntactically rooted in a name the same file imports
  from ``mcp`` / ``mcp_types`` (``Client(...)._session``,
  ``mcp.types._internal``);
* an import of a private SDK module (``mcp_types._types``) or of a private
  name from an SDK module (``from mcp.x import _y``), and a string literal
  naming a private SDK module (``importlib.import_module("mcp.server._otel")``).

Known limits: this is a lint, not a proof. It does not see

* a private name RKA also defines (``_session``, ``_client``, ``_connection``
  and others) accessed on a variable that merely holds an
  SDK object (``client = Client(...); client._session``);
* an attribute or module name computed at run time (``getattr(x, name)``,
  ``"_" + "tool_manager"``, an f-string);
* code outside the scanned directories, or not written in Python.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Files whose definitions count as RKA's own names.
OWN = ("rka", "scripts", "tests", "plugin")
# Scanned for violations; eval-harness does not import the SDK today.
SCANNED = (*OWN, "eval-harness")
ADAPTER = ROOT / "rka" / "mcp" / "sdk_compat.py"
SDK_PACKAGES = ("mcp", "mcp_types")
PRIVATE_SDK_MODULE = re.compile(r"(mcp|mcp_types)(\.\w+)*\._\w+(\.\w+)*")

# Private SDK attributes Core has used, or that the SDK docs name as the
# workaround for a missing public API. Flagged even if RKA defines the name.
KNOWN_SDK_PRIVATE = frozenset(
    {
        "_tool_manager",
        "_mcp_server",
        "_lowlevel_server",
        "_resource_manager",
        "_prompt_manager",
        "_request_handlers",
        "_notification_handlers",
        "_session_manager",
        "_custom_starlette_routes",
    }
)
ATTR_FUNCTIONS = {"getattr", "setattr", "hasattr", "delattr"}


def _private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _python_files(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" not in path.parts and "node_modules" not in path.parts:
            yield path


def _defined_names(tree: ast.AST) -> set[str]:
    """Private names a module defines: defs, classes, assignments, attributes."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.alias):
            names.add((node.asname or node.name).split(".")[0])
    return {name for name in names if _private(name)}


@cache
def _sdk_private_names() -> frozenset[str]:
    names: set[str] = set()
    for package in SDK_PACKAGES:
        spec = importlib.util.find_spec(package)
        assert spec is not None and spec.submodule_search_locations, package
        for location in spec.submodule_search_locations:
            for path in _python_files(Path(location)):
                names |= _defined_names(ast.parse(path.read_text(encoding="utf-8")))
    return frozenset(names)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _parsed(tops: tuple[str, ...]) -> dict[Path, ast.Module]:
    return {
        path: _parse(path)
        for top in tops
        if (ROOT / top).is_dir()
        for path in _python_files(ROOT / top)
    }


def _is_sdk_module(module: str) -> bool:
    return module.split(".")[0] in SDK_PACKAGES


def _sdk_bound_names(tree: ast.Module) -> set[str]:
    """Local names a file binds by importing from the SDK."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and _is_sdk_module(node.module):
            bound |= {alias.asname or alias.name for alias in node.names}
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_sdk_module(alias.name):
                    bound.add(alias.asname or alias.name.split(".")[0])
    return bound


def _root_name(node: ast.AST) -> str | None:
    while True:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        else:
            return None


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _violations(
    tree: ast.Module, flagged: frozenset[str] | set[str], sdk_private: frozenset[str] | set[str]
) -> Iterator[tuple[int, str]]:
    sdk_bound = _sdk_bound_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _private(node.attr):
            if node.attr in flagged:
                yield node.lineno, f"attribute {node.attr}"
            elif node.attr in sdk_private and _root_name(node.value) in sdk_bound:
                yield node.lineno, f"attribute {node.attr} of an SDK name"
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            args = [_string(arg) for arg in node.args]
            if name in ATTR_FUNCTIONS and len(args) >= 2 and args[1] in flagged:
                yield node.lineno, f"{name}(..., {args[1]!r})"
            elif name == "attrgetter" and any(
                part in flagged for arg in args if arg for part in arg.split(".")
            ):
                yield node.lineno, f"attrgetter({', '.join(map(repr, args))})"
        elif isinstance(node, ast.Subscript) and _string(node.slice) in flagged:
            container = node.value
            if (isinstance(container, ast.Call) and _call_name(container.func) == "vars") or (
                isinstance(container, ast.Attribute) and container.attr == "__dict__"
            ):
                yield node.lineno, f"[{_string(node.slice)!r}] on vars()/__dict__"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if PRIVATE_SDK_MODULE.fullmatch(node.value):
                yield node.lineno, f"private SDK module named {node.value!r}"
        elif isinstance(node, ast.ImportFrom) and node.module and _is_sdk_module(node.module):
            if any(_private(part) for part in node.module.split(".")):
                yield node.lineno, f"import from private module {node.module}"
            for alias in node.names:
                if _private(alias.name):
                    yield node.lineno, f"import of private {node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_sdk_module(alias.name) and any(
                    _private(part) for part in alias.name.split(".")
                ):
                    yield node.lineno, f"import of private module {alias.name}"


@cache
def _flagged() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """(flagged names, all SDK private names, SDK private names RKA defines)."""
    ours: set[str] = set()
    for tree in _parsed(OWN).values():
        ours |= _defined_names(tree)
    sdk_private = _sdk_private_names()
    return (sdk_private - ours) | KNOWN_SDK_PRIVATE, sdk_private, sdk_private & ours


def test_rka_code_uses_no_private_sdk_attribute():
    flagged, sdk_private, _ = _flagged()
    found = [
        f"{path.relative_to(ROOT)}:{line}: {what}"
        for path, tree in _parsed(SCANNED).items()
        if path != ADAPTER
        for line, what in _violations(tree, flagged, sdk_private)
    ]
    assert not found, "private MCP SDK access outside rka/mcp/sdk_compat.py:\n  " + "\n  ".join(
        found
    )


def test_the_scan_sees_the_patterns_it_forbids():
    """Guard the guard: each forbidden shape is reported, and nothing else."""
    flagged = set(KNOWN_SDK_PRIVATE) | {"_tool_input_schema"}
    sdk_private = flagged | {"_session"}
    lines = [
        "from mcp import Client",  # 1
        "import mcp.types",  # 2
        "from mcp_types._types import Tool",  # 3
        "import mcp_types._types",  # 4
        "from mcp.server.runner import _has_modern_envelope",  # 5
        "server._tool_manager.list_tools()",  # 6
        "server._lowlevel_server.add_request_handler",  # 7
        "getattr(server, '_mcp_server')",  # 8
        "server._tool_input_schema('x')",  # 9
        "importlib.import_module('mcp.server._otel')",  # 10
        "__import__('mcp_types._v2025_11_25.types')",  # 11
        "operator.attrgetter('_tool_manager.list_tools')",  # 12
        "vars(server)['_tool_manager']",  # 13
        "server.__dict__['_lowlevel_server']",  # 14
        "Client(server)._session",  # 15
        "mcp.types._session()",  # 16
        # Not flagged: RKA's own names and modules, and the known limits.
        "server._session",
        "client = Client(server); client._session",
        "getattr(server, name)",
        "'mcp.server.mcpserver'",
        "'rka._private'",
        "core._TOOL_REGISTRY['x']",
    ]
    found = sorted(
        {line for line, _ in _violations(ast.parse("\n".join(lines)), flagged, sdk_private)}
    )
    assert found == list(range(3, 17))
    # The names the scan derives from the installed SDK.
    flagged_live, sdk_private_live, shared = _flagged()
    assert {"_lowlevel_server", "_tool_manager"} <= sdk_private_live
    assert KNOWN_SDK_PRIVATE <= flagged_live
    # Private SDK names RKA also defines are only caught on an SDK-rooted
    # expression (see the module docstring). Listed so a new one is noticed.
    assert {"_session", "_client"} <= shared
