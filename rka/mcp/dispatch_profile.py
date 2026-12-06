"""Which typed operations the default ``rka_query`` / ``rka_execute`` expose.

The full discriminated unions carry every operation that still exists in this
repository, including frozen Writer adapters, shelved Agentic operations and
Core-legacy session helpers. Those are not part of the supported Core contract,
yet every one of their branches was sent to every client at connect time.

The default profile therefore advertises Core-owned operations only. Setting
``RKA_COMPAT_OPERATIONS=1`` restores the full unions for callers that still
read, audit or migrate legacy state. Like ``RKA_LEGACY_TOOLS``, the flag is
read once, when the MCP server module is imported.
"""

from __future__ import annotations

import os
from typing import Annotated, Any, Union, get_args, get_origin

from pydantic import BeforeValidator

from rka.contracts import AGENTIC_UNSUPPORTED, CORE, CORE_LEGACY, WRITER_COMPATIBILITY
from rka.mcp.operations_schema import operation_contract_disposition

COMPAT_OPERATIONS_ENV = "RKA_COMPAT_OPERATIONS"

_OWNER = {
    WRITER_COMPATIBILITY: "a frozen Writer compatibility operation",
    AGENTIC_UNSUPPORTED: "a shelved Agentic operation",
    CORE_LEGACY: "a Core-legacy operation",
}


def compat_operations_enabled() -> bool:
    return os.environ.get(COMPAT_OPERATIONS_ENV, "0") == "1"


def _split(union: Any) -> tuple[tuple[type, ...], tuple[Any, ...]]:
    if get_origin(union) is not Annotated:
        raise TypeError("dispatch union must be Annotated[Union[...], Field(discriminator=...)]")
    inner, *metadata = get_args(union)
    return get_args(inner), tuple(metadata)


def _operation(model: type) -> str:
    return model.model_fields["operation"].default  # type: ignore[attr-defined]


def hidden_operations(union: Any) -> frozenset[str]:
    """Operations in ``union`` that the default profile does not advertise."""
    members, _ = _split(union)
    return frozenset(
        _operation(model)
        for model in members
        if operation_contract_disposition(_operation(model)) != CORE
    )


def hidden_operation_message(operation: str) -> str:
    owner = _OWNER.get(operation_contract_disposition(operation), "not a supported Core operation")
    return (
        f"Operation {operation!r} is {owner} and is not exposed by the default "
        f"RKA Core MCP profile. Start the MCP server with {COMPAT_OPERATIONS_ENV}=1 "
        f"to call it, or see rka_describe({operation!r}) for migration guidance."
    )


def active_union(union: Any, *, compat: bool | None = None) -> Any:
    """Return the union a dispatch tool should advertise for this process."""
    if compat_operations_enabled() if compat is None else compat:
        return union
    members, metadata = _split(union)
    hidden = hidden_operations(union)
    kept = tuple(model for model in members if _operation(model) not in hidden)

    def reject_hidden(value: Any) -> Any:
        # Without this, a hidden operation fails as a discriminator mismatch
        # that lists every remaining tag and says nothing about the profile.
        operation = value.get("operation") if isinstance(value, dict) else None
        if isinstance(operation, str) and operation in hidden:
            raise ValueError(hidden_operation_message(operation))
        return value

    return Annotated[(Union[kept], *metadata, BeforeValidator(reject_hidden))]  # noqa: UP007
