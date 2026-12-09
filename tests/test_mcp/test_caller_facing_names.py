"""Text shown to a caller names only tools the caller can call.

Since Core 3.1 (ADR 0019) the per-operation handlers (``rka_add_note``,
``rka_flag_stale``, ...) are internal functions, not MCP tools. An error
message, hint or ``fix_action`` that tells the caller to "use
rka_flag_stale" sends it to a tool that does not exist; the typed form is
``rka_execute(operation='flag_stale', ...)``.

Scope, deliberately narrow so the test is precise:

- Python string literals (f-string parts included) in ``rka/mcp/**/*.py``
  (the handler modules are under ``rka/mcp/handlers/``),
  ``rka/services/*.py`` and ``rka/api/**/*.py``.
- A literal fails when it contains an ``rka_<name>`` token that is a
  registry handler which is not a startup tool, or one of the tools removed
  in 3.1.

Limits:

- Docstrings are skipped. Handler docstrings are no longer shown to any
  client; the startup tools' descriptions and the MCP prompts are checked
  by test_agent_facing_text.py through tools/list and prompts/get.
- A literal that is exactly a handler name is a registry lookup key
  (``_legacy("rka_add_note")``), not text for a caller, and is allowed.
- Names assembled at run time (``"rka_" + operation``) are not seen.
- Other ``rka_`` identifiers (``rka_version``, ``rka_manuscript_claim_id``)
  are not tool names and are ignored.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import rka.mcp.server as server

REPO = Path(__file__).resolve().parents[2]

REMOVED_IN_3_1 = {
    "rka_load_tools",
    "rka_help",
    "rka_list_tools",
    "rka_record_note",
    "rka_record_decision",
    "rka_record_literature",
    "rka_mission",
    "rka_checkpoint",
    "rka_review",
    "rka_session",
    "rka_ask",
    "rka_export",
    "rka_generate_claude_md",
    "rka_set_project",
}

_TOKEN = re.compile(r"\brka_[a-z][a-z0-9_]*\b")


def _sources() -> list[Path]:
    return (
        sorted((REPO / "rka/mcp").rglob("*.py"))
        + sorted((REPO / "rka/services").glob("*.py"))
        + sorted((REPO / "rka/api").rglob("*.py"))
    )


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr):
                value = body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.add(id(value))
    return found


def _uncallable_names() -> set[str]:
    startup = {name for name, record in server._TOOL_REGISTRY.items() if record["startup"]}
    startup.add("rka_start_session")  # a startup tool with RKA_SKILL_TOOLS=1
    return (set(server._TOOL_REGISTRY) | REMOVED_IN_3_1) - startup


def _offenders() -> list[str]:
    registry = set(server._TOOL_REGISTRY)
    uncallable = _uncallable_names()
    found = []
    for path in _sources():
        tree = ast.parse(path.read_text())
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in docstrings or node.value in registry:
                continue
            names = set(_TOKEN.findall(node.value)) & uncallable
            if names:
                where = f"{path.relative_to(REPO)}:{node.lineno}"
                found.append(f"{where} {sorted(names)}: {node.value[:80]!r}")
    return found


def test_caller_facing_strings_name_only_callable_tools() -> None:
    assert _offenders() == []


def test_the_guard_sees_an_offending_literal(tmp_path, monkeypatch) -> None:
    """The scan must catch the pattern it exists for, not pass vacuously."""
    sample = tmp_path / "rka" / "services"
    sample.mkdir(parents=True)
    (sample / "sample.py").write_text(
        '"""Docstrings may say rka_flag_stale."""\n'
        'HINT = "use rka_flag_stale if it is stale"\n'
        'KEY = "rka_flag_stale"\n'
        "OK = \"use rka_execute(operation='flag_stale')\"\n"
    )
    monkeypatch.setattr("tests.test_mcp.test_caller_facing_names.REPO", tmp_path, raising=True)
    (tmp_path / "rka" / "mcp").mkdir()
    (tmp_path / "rka" / "api").mkdir()
    # Handlers live in a subpackage since #182; a flat rka/mcp/*.py glob
    # would miss them.
    (tmp_path / "rka" / "mcp" / "handlers").mkdir()
    (tmp_path / "rka" / "mcp" / "handlers" / "planted.py").write_text(
        'HINT = "call rka_flag_stale instead"\n'
    )
    offenders = _offenders()
    assert len(offenders) == 2
    assert any("rka/mcp/handlers/planted.py:1" in o for o in offenders)
    assert any("sample.py:2" in o for o in offenders)
