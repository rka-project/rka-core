"""Hook system handlers and the bulk-update maintenance handler.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

import json

from rka.mcp.operation_args import (
    BulkUpdateItem as _BulkUpdateItem,
)
from rka.mcp.result import (
    error_result,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Hook System v1 (Mission 2 Phase B)
# ============================================================
# 8 tools: registration (add/list/enable/disable/delete) + audit
# (executions) + notifications queue (list/clear). Per
# Historical SQL and scheduled-only MCP handlers remain readable but are
# unsupported. Core only registers/enables/executes brain_notify handlers.


@tool(category="hooks")
async def rka_add_hook(
    event: str,
    handler_type: str,
    handler_config: dict,
    name: str,
    enabled: bool = True,
    created_by: str = "pi",
    *,
    project_id: str,
) -> str:
    """Register a lifecycle hook for the active project.

    Args:
        event: One of session_start | post_journal_create | post_claim_extract
            | post_record_outcome | periodic.
        handler_type: Only brain_notify is supported. SQL and scheduled-only
            MCP handlers return a tool error from the REST HTTP 422 rejection.
            - brain_notify: appends a hook_triggered event to the change
              ledger, read with changes_since. config =
              ``{severity, content_template}`` where content_template is a
              dict with ``{key}`` interpolation references.
        handler_config: handler-type-specific config dict.
        name: human label for the hook.
        enabled: defaults to True.
        created_by: pi | brain | executor | system. Defaults to pi.
    """
    async with _client(project_id) as c:
        r = await c.post(
            "/api/hooks",
            json={
                "event": event,
                "handler_type": handler_type,
                "handler_config": handler_config,
                "name": name,
                "enabled": enabled,
                "created_by": created_by,
            },
        )
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_list_hooks(
    event: str | None = None,
    enabled_only: bool = False,
    *,
    project_id: str,
) -> str:
    """List hooks registered for the active project.

    Args:
        event: Optional event filter.
        enabled_only: If True, only return hooks with enabled=true.
    """
    async with _client(project_id) as c:
        params = {}
        if event:
            params["event"] = event
        if enabled_only:
            params["enabled_only"] = "true"
        r = await c.get("/api/hooks", params=params)
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_enable_hook(hook_id: str, *, project_id: str) -> str:
    """Enable a previously-disabled hook."""
    async with _client(project_id) as c:
        r = await c.put(f"/api/hooks/{hook_id}/enable")
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_disable_hook(hook_id: str, *, project_id: str) -> str:
    """Disable a hook without deleting it. Re-enable later via rka_enable_hook."""
    async with _client(project_id) as c:
        r = await c.put(f"/api/hooks/{hook_id}/disable")
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_delete_hook(hook_id: str, *, project_id: str) -> str:
    """Delete a hook permanently. Cascades to hook_executions via FK."""
    async with _client(project_id) as c:
        r = await c.delete(f"/api/hooks/{hook_id}")
        if r.status_code == 404:
            return error_result({"error": "hook_not_found", "hook_id": hook_id})
        _raise_with_detail(r)
        return json.dumps({"deleted": hook_id})


@tool(category="hooks")
async def rka_get_hook_executions(
    hook_id: str | None = None,
    since: str | None = None,
    status: str | None = None,
    limit: int = 100,
    *,
    project_id: str,
) -> str:
    """Query the hook_executions audit log.

    Args:
        hook_id: Optional filter to a single hook.
        since: ISO-8601 timestamp; only return executions at or after this time.
        status: Optional filter — success | error | aborted_depth_limit | skipped_disabled.
        limit: Max rows (cap 500).
    """
    async with _client(project_id) as c:
        params: dict[str, str] = {"limit": str(min(limit, 500))}
        if hook_id:
            params["hook_id"] = hook_id
        if since:
            params["since"] = since
        if status:
            params["status"] = status
        r = await c.get("/api/hooks/executions/list", params=params)
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_get_brain_notifications(
    since: str | None = None,
    include_cleared: bool = False,
    limit: int = 100,
    *,
    project_id: str,
) -> str:
    """Read the brain_notifications queue. Default: only uncleared rows.

    Args:
        since: ISO-8601; only return notifications created at/after.
        include_cleared: Include already-cleared notifications.
        limit: Max rows (cap 500).
    """
    async with _client(project_id) as c:
        params: dict[str, str] = {
            "limit": str(min(limit, 500)),
            "include_cleared": "true" if include_cleared else "false",
        }
        if since:
            params["since"] = since
        r = await c.get("/api/notifications", params=params)
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="hooks")
async def rka_clear_brain_notifications(ids: list[str], *, project_id: str) -> str:
    """Mark a list of brain_notifications as cleared (read).

    Args:
        ids: List of bnt_... notification IDs.
    """
    async with _client(project_id) as c:
        r = await c.post("/api/notifications/clear", json={"ids": ids})
        _raise_with_detail(r)
        return json.dumps(r.json(), indent=2)


@tool(category="maintenance")
async def rka_bulk_update(
    updates: list[dict],
    *,
    project_id: str,
) -> str:
    """PRIMARY FIELD: updates. Validated best-effort entity updates.

    Canonical items are flat: ``entity_type`` + ``id`` + update fields.
    The historical nested ``data={...}`` shape remains accepted. The full
    batch is validated before the first HTTP request, but the requests are
    independent and can partially succeed; this operation is not atomic.

    Args:
        updates: List of updates (PRIMARY FIELD), e.g. [{"entity_type":
            "journal", "id": "jrn_01...", "status": "superseded"}]
    """
    prepared: list[tuple[int, str, str, str, dict]] = []
    errors: list[str] = []
    for i, upd in enumerate(updates):
        try:
            item = _BulkUpdateItem.model_validate(upd)
            data = item.normalized_data()
        except Exception as exc:
            detail = " ".join(str(exc).split())
            errors.append(f"[{i}] invalid update: {detail[:300]}")
            continue
        endpoint = {
            "note": f"/api/notes/{item.id}",
            "journal": f"/api/notes/{item.id}",
            "decision": f"/api/decisions/{item.id}",
            "literature": f"/api/literature/{item.id}",
        }[item.entity_type]
        prepared.append((i, item.entity_type, item.id, endpoint, data))

    # Structural/data errors abort the whole batch before any write. Runtime
    # HTTP failures can still leave earlier valid requests applied, which is
    # why the public contract explicitly describes this as best-effort.
    results: list[str] = []
    if not errors:
        async with _client(project_id) as c:
            for i, etype, eid, endpoint, data in prepared:
                try:
                    r = await c.put(endpoint, json=data)
                    if r.status_code >= 300:
                        errors.append(f"[{i}] {etype} {eid} -> {r.status_code}: {r.text[:100]}")
                        continue

                    readback = r.json()
                    mismatched = [
                        key for key, expected in data.items() if readback.get(key) != expected
                    ]
                    if mismatched:
                        errors.append(
                            f"[{i}] {etype} {eid} -> write response mismatch for "
                            f"fields={','.join(mismatched)} (write may have occurred)"
                        )
                        continue
                    results.append(f"[{i}] {etype} {eid} OK fields={','.join(data.keys())}")
                except Exception as exc:
                    errors.append(f"[{i}] {etype} {eid} -> error: {str(exc)[:100]}")

    summary = f"Updated {len(results)}/{len(updates)}"
    if errors:
        summary += f" ({len(errors)} errors)"
    lines = [summary, ""]
    if results:
        lines.append("Successes:")
        lines.extend(results[:20])
        if len(results) > 20:
            lines.append(f"  ... and {len(results) - 20} more")
    if errors:
        lines.append("Errors:")
        lines.extend(errors)
    return "\n".join(lines)
