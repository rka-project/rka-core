"""RKA code reaches the MCP SDK through its public API only (#242).

A major SDK release is free to rename or remove anything private, and 2.x did
(``FastMCP._mcp_server`` became ``MCPServer._lowlevel_server``; the lowlevel
``request_handlers`` dict went away). Since the 2.x migration Core uses no
private SDK attribute. If one ever becomes unavoidable, it goes in
``rka/mcp/sdk_compat.py``, whose docstring lists each use and why, and every
caller goes through that module; that file is the only one this scan skips.

The scan walks every Python file under rka/, scripts/, tests/ and plugin/ and
fails on:

* an attribute access ``x._name`` (or ``getattr(x, "_name")``) where
  ``_name`` is a private name the installed SDK defines and RKA code does not
  define itself, or one of the SDK's well-known private attributes;
* an import of a private SDK module (``mcp_types._types``) or of a private
  name from an SDK module (``from mcp.x import _y``).
"""

from __future__ import annotations

import ast
import importlib.util
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("rka", "scripts", "tests", "plugin")
ADAPTER = ROOT / "rka" / "mcp" / "sdk_compat.py"
SDK_PACKAGES = ("mcp", "mcp_types")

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


def _sdk_private_names() -> set[str]:
    names: set[str] = set()
    for package in SDK_PACKAGES:
        spec = importlib.util.find_spec(package)
        assert spec is not None and spec.submodule_search_locations, package
        for location in spec.submodule_search_locations:
            for path in _python_files(Path(location)):
                names |= _defined_names(ast.parse(path.read_text(encoding="utf-8")))
    return names


def _parsed_rka_files() -> dict[Path, ast.Module]:
    return {
        path: ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for top in SCANNED
        if (ROOT / top).is_dir()
        for path in _python_files(ROOT / top)
    }


def _is_sdk_module(module: str) -> bool:
    return module.split(".")[0] in SDK_PACKAGES


def _violations(tree: ast.Module, flagged: set[str]) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in flagged:
            yield node.lineno, f"attribute {node.attr}"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "setattr", "hasattr", "delattr"}
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in flagged
        ):
            yield node.lineno, f"{node.func.id}(..., {node.args[1].value!r})"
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


def test_rka_code_uses_no_private_sdk_attribute():
    files = _parsed_rka_files()
    ours: set[str] = set()
    for tree in files.values():
        ours |= _defined_names(tree)
    flagged = (_sdk_private_names() - ours) | KNOWN_SDK_PRIVATE

    found = [
        f"{path.relative_to(ROOT)}:{line}: {what}"
        for path, tree in files.items()
        if path != ADAPTER
        for line, what in _violations(tree, flagged)
    ]
    assert not found, (
        "private MCP SDK access outside rka/mcp/sdk_compat.py:\n  " + "\n  ".join(found)
    )


def test_the_scan_sees_the_patterns_it_forbids():
    """Guard the guard: each forbidden shape is reported."""
    flagged = set(KNOWN_SDK_PRIVATE) | {"_tool_input_schema"}
    source = "\n".join(
        [
            "from mcp_types._types import Tool",
            "import mcp_types._types",
            "from mcp.server.runner import _has_modern_envelope",
            "mcp._tool_manager.list_tools()",
            "mcp._lowlevel_server.add_request_handler",
            "getattr(mcp, '_mcp_server')",
            "mcp._tool_input_schema('x')",
        ]
    )
    lines = sorted(line for line, _ in _violations(ast.parse(source), flagged))
    assert lines == [1, 2, 3, 4, 5, 6, 7]
    # SDK-private names the scan derives from the installed SDK.
    assert {"_lowlevel_server", "_tool_manager"} <= _sdk_private_names()
