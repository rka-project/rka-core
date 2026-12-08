"""Patch a shared MCP helper in every module that looks it up (#182).

Until #182 every handler lived in ``rka/mcp/server.py``, so
``monkeypatch.setattr(server, "_client", fake)`` reached all of them. The
handlers now live in ``rka/mcp/handlers/*.py`` and the shared runtime in
``rka/mcp/core.py``; each of those modules binds the helpers it imports under
its own name, and ``rka.mcp.server`` only re-exports them. A patch on the
``server`` attribute alone no longer reaches a handler.

``patch_shared`` patches the name in every RKA MCP module whose binding is the
same object that ``rka.mcp.server`` exposes, which is where it is actually
looked up. It refuses a name that no module binds.
"""

from __future__ import annotations

import sys
from types import ModuleType

import rka.mcp.server as server

_MISSING = object()


def _mcp_modules() -> list[ModuleType]:
    names = sorted(
        name
        for name in sys.modules
        if name in ("rka.mcp.server", "rka.mcp.core", "rka.mcp.prompts")
        or name.startswith("rka.mcp.handlers.")
    )
    return [sys.modules[name] for name in names]


def shared_bindings(name: str) -> list[ModuleType]:
    """The modules that bind ``name`` to the object ``rka.mcp.server`` exposes."""
    current = getattr(server, name)
    found = [m for m in _mcp_modules() if vars(m).get(name, _MISSING) is current]
    assert found, f"no rka.mcp module binds {name!r}"
    return found


def patch_shared(monkeypatch, name: str, value) -> None:
    """``monkeypatch.setattr`` ``name`` everywhere it is looked up."""
    for module in shared_bindings(name):
        monkeypatch.setattr(module, name, value)
