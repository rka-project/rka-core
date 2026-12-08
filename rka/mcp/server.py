"""MCP server — thin HTTP proxy to the RKA REST API.

All tools are prefixed with `rka_` for namespace isolation.
The server keeps lightweight per-session state for session digest.
"""

from __future__ import annotations

import logging
import os


# RKA_LEGACY_TOOLS was removed in Core 3.1 (ADR 0019). A deployment that
# still sets it gets the five-tool surface; say so once, on stderr (stdout
# is the MCP stdio channel), instead of ignoring it silently.
if os.environ.get("RKA_LEGACY_TOOLS"):
    logging.getLogger(__name__).warning(
        "RKA_LEGACY_TOOLS is set but has no effect since RKA Core 3.1 "
        "(ADR 0019, docs/adr/0019-retire-the-legacy-mcp-tool-surface-in-3.1.md): "
        "the per-operation tools were removed; use rka_query / rka_execute."
    )

# ---------------------------------------------------------------------------
# Stable import path (#182)
# ---------------------------------------------------------------------------
# The shared runtime lives in rka/mcp/core.py, the internal handlers in
# rka/mcp/handlers/ and the prompts in rka/mcp/prompts.py. Every top-level
# name the single-file module had is re-exported here so that
# `rka.mcp.server.<name>` keeps resolving. Importing any handler module runs
# rka/mcp/handlers/__init__.py, which imports them all in registry order.
# A test that patches a shared helper must patch it where it is looked up
# (tests/test_mcp/shared_patch.py).
import asyncio  # noqa: E402, F401
import base64  # noqa: E402, F401
import hashlib  # noqa: E402, F401
import httpx  # noqa: E402, F401
import json  # noqa: E402, F401
import re  # noqa: E402, F401
import warnings  # noqa: E402, F401

from dataclasses import (  # noqa: E402, F401
    dataclass,
    field,
)
from datetime import (  # noqa: E402, F401
    datetime,
    timezone,
)
from functools import (  # noqa: E402, F401
    wraps,
)
from mcp import (  # noqa: E402, F401
    MCPDeprecationWarning,
)
from mcp.server.mcpserver import (  # noqa: E402, F401
    Context as _MCPContext,
)
from mcp.server.mcpserver.exceptions import (  # noqa: E402, F401
    ToolError,
)
from mcp.types import (  # noqa: E402, F401
    ToolAnnotations,
)
from pathlib import (  # noqa: E402, F401
    Path,
)
from pydantic import (  # noqa: E402, F401
    Field,
)
from typing import (  # noqa: E402, F401
    Annotated,
    Any,
    Literal,
)
from rka import (  # noqa: E402, F401
    __version__,
)
from rka.mcp._enums import (  # noqa: E402, F401
    ChkTypeLit,
    ConfidenceLit,
    DecidedByLit,
    DecisionKindLit,
    EvidenceStatusLit,
    ImportanceLit,
    IngestSourceLit,
    JournalCaptureModeLit,
    MissionStatusLit,
    SourceLit,
)
from rka.mcp.embedding_status import (  # noqa: E402, F401
    embedding_summary,
    embedding_warning,
)
from rka.mcp.local_transport import (  # noqa: E402, F401
    LocalOnlyFastMCP,
    LocalOnlyMCPServer,
)
from rka.mcp.result import (  # noqa: E402, F401
    error_result,
    ErrorResult,
    with_notices,
)
from rka.models.mission import (  # noqa: E402, F401
    MissionTask,
)
from rka.mcp.core import (  # noqa: E402, F401
    _client,
    _format_validation_detail,
    _live_prompt_banner,
    _maybe_fire_session_start,
    _parse_skill_frontmatter,
    _published,
    _raise_with_detail,
    _read_skill,
    _record_entity,
    _safe_skill_path,
    _session,
    _SKILL_ENTRYPOINTS,
    _SKILL_READ_ANNOTATIONS,
    _SKILL_TOOLS_ALWAYS_ON,
    _SKILLS_DIR,
    _strip_none,
    _strip_schema_titles,
    _tick,
    _TOOL_REGISTRY,
    API_TIMEOUT,
    API_URL,
    CheckpointTypeLiteral,
    ConfidenceLiteral,
    DecidedByLiteral,
    DecisionKindLiteral,
    ImportanceLiteral,
    IngestSourceLiteral,
    mcp,
    MCPSessionState,
    MissionStatusLiteral,
    RKA_INSTRUCTIONS,
    RKAMCPServer,
    SkillNameLiteral,
    SourceLiteral,
    tool,
)
from rka.mcp.handlers.knowledge import (  # noqa: E402, F401
    _note_creation_message,
    rka_add_decision,
    rka_add_literature,
    rka_add_note,
    rka_correct_note_attribution,
    rka_get_note_attribution_history,
    rka_get_note_write_receipt,
    rka_link_literature_to_zotero,
    rka_update_decision,
    rka_update_literature,
    rka_update_note,
)
from rka.mcp.handlers.decision_ux import (  # noqa: E402, F401
    rka_get_calibration_metrics,
    rka_present_decision,
    rka_record_outcome,
    rka_record_pi_selection,
)
from rka.mcp.handlers.hooks import (  # noqa: E402, F401
    rka_add_hook,
    rka_bulk_update,
    rka_clear_brain_notifications,
    rka_delete_hook,
    rka_disable_hook,
    rka_enable_hook,
    rka_get_brain_notifications,
    rka_get_hook_executions,
    rka_list_hooks,
)
from rka.mcp.handlers.missions import (  # noqa: E402, F401
    _MISSION_PROVENANCE_KEYS,
    _only,
    _REPORT_EXECUTION_KEYS,
    _report_lines,
    rka_create_mission,
    rka_get_mission,
    rka_get_report,
    rka_submit_report,
    rka_update_mission,
    rka_update_mission_status,
)
from rka.mcp.handlers.checkpoints import (  # noqa: E402, F401
    rka_create_gate,
    rka_evaluate_gate,
    rka_get_checkpoints,
    rka_resolve_checkpoint,
    rka_submit_checkpoint,
)
from rka.mcp.handlers.retrieval import (  # noqa: E402, F401
    _currency_marker,
    rka_get,
    rka_get_decision_tree,
    rka_get_journal,
    rka_get_literature,
    rka_search,
)
from rka.mcp.handlers.projects import (  # noqa: E402, F401
    rka_create_project,
    rka_get_status,
    rka_list_projects,
    rka_portfolio_overview,
    rka_update_status,
)
from rka.mcp.handlers.academic_import import (  # noqa: E402, F401
    rka_batch_import,
    rka_enrich_doi,
    rka_export_mermaid,
    rka_import_bibtex,
    rka_ingest_document,
)
from rka.mcp.handlers.context import (  # noqa: E402, F401
    rka_eviction_sweep,
    rka_get_context,
    rka_summarize,
)
from rka.mcp.handlers.academic_search import (  # noqa: E402, F401
    _add_search_result,
    _ARXIV_FIELD_PREFIX,
    _arxiv_search_query,
    _failure_reason,
    _import_outcome,
    _xml_text,
    rka_search_arxiv,
    rka_search_semantic_scholar,
)
from rka.mcp.handlers.workspace import (  # noqa: E402, F401
    rka_bootstrap_workspace,
    rka_review_bootstrap,
    rka_scan_workspace,
    rka_scan_workspace_tree,
)
from rka.mcp.handlers.graph import (  # noqa: E402, F401
    rka_get_ego_graph,
    rka_get_graph,
    rka_graph_stats,
)
from rka.mcp.handlers.session import (  # noqa: E402, F401
    rka_generate_summary,
    rka_reset_session,
    rka_session_digest,
)
from rka.mcp.handlers.research_map import (  # noqa: E402, F401
    rka_get_claim_scope,
    rka_get_claims,
    rka_get_interpretation_candidates,
    rka_get_research_map,
    rka_list_clusters,
    rka_set_claim_scope,
)
from rka.mcp.handlers.sources import (  # noqa: E402, F401
    _read_registered_source_file,
    rka_admit_source_interpretation,
    rka_create_interpretation_candidate,
    rka_get_sources,
    rka_register_source,
    rka_triage_interpretation_candidate,
)
from rka.mcp.handlers.experiments import (  # noqa: E402, F401
    rka_add_evidence_locator,
    rka_append_experiment_plan,
    rka_create_experiment,
    rka_create_experiment_run,
    rka_get_execution_audits,
    rka_get_experiment_observations,
    rka_get_experiment_runs,
    rka_get_experiments,
    rka_record_execution_audit,
    rka_record_experiment_observation,
    rka_transition_experiment,
    rka_transition_experiment_run,
)
from rka.mcp.handlers.manuscript_planning import (  # noqa: E402, F401
    rka_append_planning_artifact_version,
    rka_compare_planning_branches,
    rka_create_planning_branch,
    rka_create_planning_evaluation_mission,
    rka_get_planning_argument_workflow,
    rka_get_planning_artifact_versions,
    rka_get_planning_branches,
    rka_get_planning_evaluation_events,
    rka_get_planning_evaluation_workflow,
    rka_get_planning_promotions,
    rka_prepare_manuscript_outline_proposal,
    rka_prepare_planning_contribution,
    rka_prepare_planning_evaluation_result,
    rka_promote_planning_research_question,
    rka_ratify_planning_contribution,
    rka_resume_planning,
    rka_transition_planning_branch,
)
from rka.mcp.handlers.semantic_patches import (  # noqa: E402, F401
    rka_apply_semantic_patch_proposal,
    rka_create_semantic_patch_proposal,
    rka_generate_lm_studio_semantic_patch,
    rka_get_semantic_patch_proposals,
    rka_get_semantic_patch_schema,
    rka_prepare_semantic_patch_context,
    rka_reject_semantic_patch_proposal,
)
from rka.mcp.handlers.claims import (  # noqa: E402, F401
    _assign_cluster_claims,
    _attempt_writes,
    _raise_cluster_write_failure,
    _raise_incomplete_write,
    rka_add_interpretation_hint,
    rka_assign_claims_to_cluster,
    rka_create_cluster,
    rka_extract_claims,
)
from rka.mcp.handlers.provenance import (  # noqa: E402, F401
    _PROVENANCE_DEPENDENT_ENDPOINT,
    _provenance_dependent_endpoint,
    _provenance_disagreements,
    _provenance_endpoint_type,
    _provenance_neighbor,
    _walk_provenance_edges,
    rka_belief_as_of,
    rka_claim_verification_pack,
    rka_collect_report_context,
    rka_mission_guard,
    rka_multi_hop_retrieval,
    rka_staleness_impact,
    rka_supersede_decision,
    rka_trace_provenance,
)
from rka.mcp.handlers.review import (  # noqa: E402, F401
    _CLAIM_ACTION_RESULT,
    _normalize_claim_actions,
    _REVIEW_QUEUE_PAGE,
    rka_get_review_queue,
    rka_resolve_contradiction,
    rka_review_claims,
    rka_review_cluster,
)
from rka.mcp.handlers.researcher import (  # noqa: E402, F401
    rka_advance_rq,
    rka_assemble_evidence,
    rka_check_integrity,
    rka_get_changelog,
    rka_merge_clusters,
    rka_process_paper,
    rka_split_cluster,
)
from rka.mcp.handlers.freshness import (  # noqa: E402, F401
    rka_check_freshness,
    rka_detect_contradictions,
    rka_flag_stale,
    rka_link_supersession,
    rka_orphan_supersedes,
    rka_record_directive_dependency,
    rka_resolve_stale,
)
from rka.mcp.handlers.maintenance import (  # noqa: E402, F401
    rka_get_pending_maintenance,
)
from rka.mcp.handlers.manuscript import (  # noqa: E402, F401
    rka_changes_since,
    rka_create_native_manuscript,
    rka_create_native_manuscript_checkpoint,
    rka_get_manuscript,
    rka_get_manuscript_context,
    rka_get_manuscript_impact,
    rka_get_manuscript_outline,
    rka_get_manuscript_readiness,
    rka_get_manuscript_reference_manifest,
    rka_get_manuscript_spine,
    rka_get_manuscript_writing_candidates,
    rka_get_reference_validation_status,
    rka_ratify_manuscript_claim,
    rka_record_manuscript_verification_attestation,
    rka_register_manuscript,
    rka_replace_manuscript_reference_manifest,
    rka_resolve_entities,
    rka_resolve_native_manuscript_checkpoint,
    rka_transition_manuscript_phase,
    rka_update_native_manuscript,
    rka_upsert_argument_spine,
)

# v2.7.0 — Pydantic discriminated-union import. This is the typed-arg
# surface for rka_query / rka_execute.
from rka.mcp.operation_args import (  # noqa: E402, F401  (post-helper-import)
    BulkUpdateItem as _BulkUpdateItem,
    ExecuteArgsUnion as _FullExecuteArgsUnion,
    QueryArgsUnion as _FullQueryArgsUnion,
)
from rka.mcp.dispatch_profile import active_union as _active_union  # noqa: E402

# Default profile: Core-owned operations only. RKA_COMPAT_OPERATIONS=1 restores
# the frozen Writer, shelved Agentic and Core-legacy branches (read at import).
_QueryArgsUnion = _active_union(_FullQueryArgsUnion)
_ExecuteArgsUnion = _active_union(_FullExecuteArgsUnion)
from rka.mcp.verb_dispatch import (  # noqa: E402, F811
    dispatch_execute_typed as _dispatch_execute_typed,
    dispatch_query_typed as _dispatch_query_typed,
)


def _timeout_error(exc: httpx.TimeoutException) -> ErrorResult:
    """Render an httpx timeout as something a caller can act on.

    `str(httpx.ReadTimeout())` is the empty string, so a timed-out dispatch
    surfaced as a tool error with no message at all — indistinguishable from
    a crash, and silent about which endpoint or ceiling was involved. Nothing
    in this module caught httpx exceptions: `_raise_with_detail` only ever
    sees a response, and a timeout is raised before one exists.

    A client-side timeout does not stop the server, which keeps working on
    the request after the caller has given up. Say so, rather than implying
    the operation was cancelled.
    """
    # `exc.request` is a property that raises RuntimeError when unset, so
    # `getattr(exc, "request", None)` does not fall back — it propagates, and
    # the renderer crashes on exactly the case it exists to describe.
    try:
        req = exc.request
        where = f"{req.method} {req.url.path}"
    except RuntimeError:
        where = "the API"
    return error_result(
        {
            "error": "api_timeout",
            "kind": type(exc).__name__,
            "message": (
                f"No response from {where} within the client timeout. The server "
                "may still be working on it — this call gave up, it did not cancel "
                "the request."
            ),
            "api_url": API_URL,
        }
    )


def _deprecation_notice(args: object) -> dict | None:
    """The compatibility notice for a deprecated operation, or None."""
    operation = getattr(args, "operation", None)
    if not isinstance(operation, str):
        return None

    from rka.mcp.operations_schema import operation_deprecation

    notice = operation_deprecation(operation)
    if notice is None:
        return None
    return {
        "event": "rka.compatibility.deprecated_operation",
        "message": (
            f"RKA Core compatibility notice: '{operation}' is deprecated. "
            "Its current behavior is preserved for legacy audit and migration; "
            "use the standalone RKA Writer project for new authoring work."
        ),
        "operation": operation,
        "owner": notice.get("owner"),
        "migration_target": notice.get("migration_target"),
        "removal_milestone": notice.get("removal_milestone"),
        "removal_version": notice.get("removal_version"),
    }


async def _warn_if_deprecated_operation(
    args: object,
    ctx: _MCPContext | None,
) -> None:
    """Send the compatibility notice as an MCP log message, best effort.

    Most clients do not show log messages to the model, so the same notice is
    also attached to the tool result (see ``_finish_dispatch``); that is the
    contract. The log message must never fail the operation:

    - The SDK marks server logging deprecated (2026-07-28, SEP-2577) and
      emits an ``MCPDeprecationWarning`` on every call. It is ignored here,
      for this call only, so ``-W error`` (or ``PYTHONWARNINGS=error``)
      cannot turn it into a tool error and stderr does not fill with it.
      ``catch_warnings`` swaps the process-wide filter list for the duration
      of the await; another task warning meanwhile sees the same filters
      plus this one ignore rule.
    - Any other failure to deliver it is logged at DEBUG and dropped.
    """
    notice = _deprecation_notice(args)
    if ctx is None or notice is None:
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", MCPDeprecationWarning)
            await ctx.warning(json.dumps(notice, sort_keys=True))
    except Exception:
        logging.getLogger(__name__).debug(
            "compatibility notice not sent as an MCP log message", exc_info=True
        )


def _finish_dispatch(args: object, result: str) -> str:
    """Attach notices to a successful dispatch result; pass errors through."""
    if isinstance(result, ErrorResult):
        return result
    notice = _deprecation_notice(args)
    return with_notices(result, [notice]) if notice else result


@tool(category="dispatch", startup=True)
async def rka_query(
    args: _QueryArgsUnion,
    ctx: _MCPContext = None,  # type: ignore[assignment]
) -> str:
    """[ANY] READ from the project knowledge base. ALL reads flow through this verb.

    v2.7.0 NO-COMPROMISE typed-arg surface. The ``args`` parameter is a
    Pydantic discriminated union (keyed by ``operation``) covering every
    supported read operation. FastMCP renders the union as JSON Schema
    ``oneOf`` with per-branch enum + required-field arrays, so the
    LLM cannot emit an invalid operation, missing required field, or
    out-of-set enum value — the tool surface itself rejects pre-dispatch.

    Trigger phrases: "what's the status", "what's blocked", "search for",
    "show me decisions", "list literature", "fetch entity", "context",
    "research map", "decision tree", "ego graph", "trace provenance",
    "multi-hop", "claims", "clusters", "resolve entities", "changes since",
    "what changed", "review queue", "open checkpoints", "pending maintenance",
    "list projects", "capability discovery", "health check".

    Frozen Writer/Workbench compatibility branches remain callable but are not
    part of Core's default operation index. Use ``rka_describe('<operation>')``
    for their migration notice; use the standalone RKA Writer project for new
    authoring development.

    Args:
        args: One of the typed ``Query*Args`` models from
              ``rka.mcp.operation_args``. The model's ``operation`` field
              is the discriminator. Project-scoped operations require
              ``project_id``; the unscoped reads are ``list_projects``,
              ``capabilities``, and ``health``.

    Returns:
        JSON-string payload from the underlying REST endpoint, or a
        structured error JSON for the few legacy cases that emit one.

    NOTE: discoverability — call ``rka_describe('')`` for the
    operation-name index or ``rka_describe('<op_name>')`` for
    full per-operation schema + examples.
    """
    await _warn_if_deprecated_operation(args, ctx)
    try:
        return _finish_dispatch(args, await _dispatch_query_typed(args))
    except httpx.TimeoutException as exc:
        return _timeout_error(exc)


# ============================================================
# v2.7.0a3 — rka_describe (schema-lookup verb)
# ============================================================
# Companion to rka_query (reads) and rka_execute (writes). The LLM is
# expected to call rka_describe BEFORE invoking rka_query or rka_execute
# on an unfamiliar operation so it knows the exact parameter shape,
# enum values, required/optional fields, and any provenance
# requirements. Schema sourced from rka/mcp/operations_schema.py.

from rka.mcp.operations_schema import (  # noqa: E402
    dispatch_describe as _dispatch_describe,
)


@tool(category="dispatch", startup=True)
async def rka_describe(operation: str = "", include_preview: bool = False) -> str:
    """[ANY] LOOKUP the parameter shape and examples for any rka operation.

    Call BEFORE invoking rka_query or rka_execute on an unfamiliar
    operation. Returns: required fields, optional fields, enum values,
    examples, related operations.

    Trigger phrases: "how do I", "what arguments", "what fields",
    "schema for", "examples of", "describe operation", "what does X
    require", "what's the shape of", "tell me about the operation".

    Modes:
      - operation='<name>'   -> full schema (signature, required/optional
                                fields, enum value sets, 1-2 examples,
                                related_operations, role_tag, notes, maturity,
                                and explicit deprecation guidance when present).
      - operation=''         -> operations index grouped by tool
                                (rka_query / rka_execute); use this when you
                                want to BROWSE. Preview and deprecated
                                operations are omitted by default and reported
                                separately. Pass
                                include_preview=True to see the whole surface.
      - unknown operation    -> {error: 'unknown_operation', did_you_mean: [...]}.

    Args:
        operation: Canonical operation name (the value you would put in
            rka_query(args={"operation": ...}) or
            rka_execute(args={"operation": ...})).
            Pass '' to browse the index.
        include_preview: include preview and deprecated compatibility
            operations. Default False keeps the browse index to the default
            usage-tested surface.

    Returns:
        JSON. For a known operation: {operation, tool, category,
        summary, signature, required_fields, optional_fields, enums,
        examples, related_operations, role_tag, notes, maturity, deprecated,
        deprecation?}. For an unknown name: {error, operation,
        did_you_mean, hint}. For empty: the operations index.
    """
    return await _dispatch_describe(operation, include_preview=include_preview)


# ============================================================
# Packaged skill adapters
# ============================================================
# These two unscoped tools read only packaged assets. Publish them at startup
# so clients with a fixed tool catalog can load role guidance without dynamic
# registration. The optional session helper retains its compatibility flag;
# unlike these pure reads, its project_id can enter the session hook path.


@tool(category="skills", startup=True, annotations=_SKILL_READ_ANNOTATIONS)
async def rka_list_skills() -> str:
    """List packaged RKA skill guides available through the MCP connector.

    Returns:
        JSON array with name, description, version, role, prompt_name, and
        recommended_for fields. Use rka_read_skill(name=...) to load one.
    """
    skills: list[dict[str, str]] = []
    for name, entry in _SKILL_ENTRYPOINTS.items():
        try:
            text = _safe_skill_path(name).read_text(encoding="utf-8")
        except OSError:
            meta = {}
        else:
            meta = _parse_skill_frontmatter(text)
        skills.append(
            {
                "name": name,
                "skill_name": meta.get("name", name),
                "version": meta.get("version", ""),
                "description": meta.get("description", ""),
                "role": entry["role"],
                "recommended_for": entry["recommended_for"],
                "prompt_name": entry["prompt"],
            }
        )
    return json.dumps({"skills": skills}, indent=2)


@tool(category="skills", startup=True, annotations=_SKILL_READ_ANNOTATIONS)
async def rka_read_skill(
    name: SkillNameLiteral,
    reference: str | None = None,
) -> str:
    """Read a packaged RKA skill guide or one of its referenced files.

    This is the tool-oriented equivalent of the MCP prompt entries
    `brain_skill`, `executor_skill`, and `pi_skill`. It is visible on the
    initial tools/list. It only reads packaged files; no project data, hooks,
    or external services.

    Args:
        name: Skill package to read: brain, executor, pi, or mcp-credentials.
        reference: Optional path inside that skill directory, such as
            `workflows.md` for brain/executor. Omit to read SKILL.md.

    Returns:
        Markdown text for the requested skill file.
    """
    try:
        path = _safe_skill_path(name, reference)
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        return error_result(
            {
                "error": "skill_file_unavailable",
                "name": name,
                "reference": reference,
                "detail": str(exc),
                "hint": "Call rka_list_skills() and then request a listed skill or a relative file referenced by that skill.",
            }
        )
    rel = path.relative_to(_SKILLS_DIR.resolve())
    banner_role = name if reference is None else f"{name}:{reference}"
    return _live_prompt_banner(banner_role) + f"# Source: rka/skills/{rel}\n\n{text}"


@tool(category="skills", startup=_SKILL_TOOLS_ALWAYS_ON)
async def rka_start_session(
    role: SkillNameLiteral = "pi",
    project_id: str | None = None,
) -> str:
    """Load RKA role guidance plus a concrete session-start checklist.

    Use this at the start of a ChatGPT connector conversation. It returns the
    chosen role skill and a short set of first calls to make through
    rka_query/rka_execute. It does not mutate RKA state.

    Args:
        role: RKA role guide to load. Use `pi` for ChatGPT-as-PI cockpit,
            `brain` for strategic analysis, or `executor` for implementation.
        project_id: Optional project id to thread into the suggested calls.

    Returns:
        Markdown: role guidance followed by a session-start checklist.
    """
    skill_text = await rka_read_skill(role)
    project_hint = project_id or "prj_..."
    checklist = f"""

---

# ChatGPT Connector Session Checklist

1. If you do not know the project id, call:
   `rka_query(args={{"operation": "list_projects"}})`
2. Pin the project id in the conversation. For this session use:
   `{project_hint}`
3. Load current context:
   `rka_query(args={{"operation": "context", "project_id": "{project_hint}"}})`
4. Check open blockers:
   `rka_query(args={{"operation": "checkpoints", "project_id": "{project_hint}", "filters": {{"status": "open"}}}})`
5. Check maintenance:
   `rka_query(args={{"operation": "pending_maintenance", "project_id": "{project_hint}"}})`

For unfamiliar operations, call `rka_describe(operation="<operation_name>")`
before using `rka_query` or `rka_execute`.
"""
    return skill_text + checklist


# ============================================================
# v2.7.0a3 — rka_execute (the unified WRITE/lifecycle verb)
# ============================================================
# Companion to rka_query (reads) and rka_describe (schema lookup).
#
# This verb collapses the entire write/lifecycle surface (69
# operations) behind one Annotated[Literal] discriminator so the LLM
# sees the full enum in its inputSchema. Dispatch lives in
# rka/mcp/verb_dispatch.py::dispatch_execute, which routes to the
# existing v2.7.0a2 sub-dispatchers (record_note, record_decision,
# mission, checkpoint, review, record_literature, session) without
# duplicating REST-call code. Service layer + REST + DB schema are
# UNCHANGED.
#
# Per Decision 2 (hybrid kwarg shape):
#   - operation: Annotated[Literal[...]] discriminator at the top
#     of the signature so FastMCP renders the full enum into the
#     LLM's tool definition (pre-emission catch).
#   - project_id: top-level kwarg-only, REQUIRED for all
#     project-scoped ops; UNSCOPED for create_project + reset_session.
#   - source / confidence / importance / verbatim_input / provenance /
#     tags / phase: named common kwargs at top level so the
#     Annotated[Literal] enum promotion survives for the load-bearing
#     ones (source, confidence, importance) and the orchestrator's
#     X-RKA-Project header threading + Phase-X²' validation chain
#     continue working unchanged.
#   - All operation-specific extras flow through **kw and are
#     validated by the existing rka_enums.py infrastructure on the
#     orchestrator side + the per-op `_err("missing_field", ...)`
#     guards on the dispatcher side.


@tool(category="dispatch", startup=True)
async def rka_execute(
    args: _ExecuteArgsUnion,
    ctx: _MCPContext = None,  # type: ignore[assignment]
) -> str:
    """[BRAIN/EXECUTOR/PI] WRITE / lifecycle operations on RKA. ALL writes flow through this verb.

    v2.7.0 NO-COMPROMISE typed-arg surface. The ``args`` parameter is a
    Pydantic discriminated union (keyed by ``operation``) covering the
    Core write/lifecycle operations. FastMCP renders the union as JSON
    Schema ``oneOf`` with per-branch ``required`` arrays + per-branch
    ``enum`` constraints on every Literal-typed field. The LLM CANNOT
    emit ``confidence='confirmed'``, ``decided_by='SUPERVISOR'``,
    ``kind='research_question'`` as a free-form decision, or any other
    out-of-set enum value — the tool surface itself rejects pre-dispatch
    (closes v2.7.0 pre-mortem compromise #1).

    Cross-cutting validators (closes pre-mortem compromise #4 at the
    per-operation level): ``RecordDecisionArgs`` enforces
    ``related_journal`` non-empty; ``CreateMissionArgs`` enforces
    ``motivated_by_decision``; ``RecordNoteArgs`` enforces
    ``verbatim_input`` when ``source='pi'``; alias-collision rules on
    ``SubmitCheckpointArgs`` (description/content) and
    ``SubmitReportArgs`` (summary/content) raise pre-dispatch.

    Trigger phrases: "record a note", "log a finding", "save the
    decision", "ratify the choice", "create a mission", "submit a
    checkpoint", "raise a checkpoint", "resolve checkpoint", "create a
    gate", "supersede dec_...", "import bibtex", "enrich DOI",
    "extract claims", "create cluster", "merge clusters",
    "resolve contradiction", "flag stale", "evict knowledge",
    "scan workspace", "bootstrap workspace", "create project",
    "update mission status",
    "submit report", "advance RQ", "record PI selection",
    "record outcome", "present decision", "add hook", "enable hook",
    "clear notifications".

    Frozen Writer/Workbench compatibility branches remain callable but are not
    part of Core's default operation index. Use ``rka_describe('<operation>')``
    for their migration notice; use the standalone RKA Writer project for new
    authoring development.

    Args:
        args: One of the typed ``*Args`` models from
              ``rka.mcp.operation_args`` (e.g. ``RecordDecisionArgs``,
              ``CreateMissionArgs``, ``SubmitCheckpointArgs``,
              ``UpdateNoteArgs``, ...). The model's ``operation`` field
              is the discriminator. Project-scoped operations require
              ``project_id``; the only unscoped writes are
              ``create_project`` and ``reset_session``.

    Returns:
        JSON-string response from the underlying REST endpoint, or a
        structured error JSON.

    NOTE: discoverability — call ``rka_describe('')`` for the
    operation-name index or ``rka_describe('<op_name>')`` for
    full per-operation schema + examples.
    """
    await _warn_if_deprecated_operation(args, ctx)
    try:
        return _finish_dispatch(args, await _dispatch_execute_typed(args))
    except httpx.TimeoutException as exc:
        return _timeout_error(exc)


# ============================================================
# MCP Prompts — registered on import of rka/mcp/prompts.py
# ============================================================
from rka.mcp.prompts import (  # noqa: E402, F401
    brain_skill,
    executor_skill,
    pi_skill,
    brain_orientation,
    executor_orientation,
)
