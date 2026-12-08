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

    A JSON object gains a ``notices`` key. Any other result (prose, a JSON
    array) gets one trailing line ``notices: <json>`` so the body before it is
    unchanged.
    """
    if not notices:
        return result
    try:
        body = json.loads(result)
    except (TypeError, ValueError):
        body = None
    if isinstance(body, dict):
        body["notices"] = [*body.get("notices", []), *notices] if isinstance(
            body.get("notices"), list
        ) else notices
        return json.dumps(body, indent=2)
    return f"{result}\n\nnotices: {json.dumps(notices)}"
