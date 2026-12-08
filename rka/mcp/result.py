"""Result conventions shared by the MCP tools.

A tool result is a string. A failure must not travel as one: a caller that
checks ``isError`` would read ``{"error": ...}`` as a successful answer.
Handlers therefore return an :class:`ErrorResult`, and the tool wrapper turns
it into an MCP tool error with the same JSON body.
"""

from __future__ import annotations

import json
from typing import Any


class ErrorResult(str):
    """A JSON error body that the tool wrapper raises as ``isError=true``."""

    __slots__ = ()


def error_result(body: dict[str, Any]) -> ErrorResult:
    return ErrorResult(json.dumps(body, indent=2))


def with_notices(result: str, notices: list[dict[str, Any]]) -> str:
    """Attach machine-readable notices to a successful result.

    A JSON object gains a ``notices`` key (appended to an existing list). Prose
    gets one trailing line ``notices: <json>``. A JSON array or scalar is
    returned unchanged: wrapping it would break every caller that parses it,
    and those results come from the frozen compatibility operations, whose
    callers this notice must not break. An object whose ``notices`` key is not
    a list is left alone for the same reason.
    """
    if not notices:
        return result
    try:
        body = json.loads(result)
    except (TypeError, ValueError):
        return f"{result}\n\nnotices: {json.dumps(notices)}"
    if not isinstance(body, dict):
        return result
    existing = body.get("notices", [])
    if not isinstance(existing, list):
        return result
    body["notices"] = [*existing, *notices]
    return json.dumps(body, indent=2, ensure_ascii=False)
