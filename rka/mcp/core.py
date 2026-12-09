"""Shared MCP runtime: the FastMCP instance, the handler registry and
`tool()` decorator, per-process session state, the HTTP client, and the
helpers every handler module uses.

Split out of ``rka/mcp/server.py`` (#182); ``rka.mcp.server`` re-exports
every name defined here. Handler modules import from this module, never
from ``rka.mcp.server``.
"""

from __future__ import annotations

import httpx
import logging
import os

from dataclasses import (
    dataclass,
    field,
)
from datetime import (
    datetime,
    timezone,
)
from functools import (
    wraps,
)
from mcp.server.mcpserver.exceptions import (
    ToolError,
)
from mcp.shared.exceptions import (
    MCPError,
)
from mcp.types import (
    Tool as MCPTool,
    ToolAnnotations,
)
from pathlib import (
    Path,
)
from pydantic import (
    Field,
)
from typing import (
    Annotated,
    Any,
    Literal,
)
from rka import (
    __version__,
)
from rka.mcp._enums import (
    ChkTypeLit,
    ConfidenceLit,
    DecidedByLit,
    DecisionKindLit,
    ImportanceLit,
    IngestSourceLit,
    MissionStatusLit,
    SourceLit,
)
from rka.mcp.local_transport import (
    LocalOnlyMCPServer,
)
from rka.mcp.result import (
    ErrorResult,
)


# ---------------------------------------------------------------------------
# v2.6.2 — Annotated[Literal] enum type aliases for WRITE_TOOLS
# ---------------------------------------------------------------------------
# Promotes the canonical RKA enum values from docstring-only declarations
# (where LLMs would have to read prose to learn the allowed set) into
# FastMCP-rendered `inputSchema.properties.*.enum`. LLM clients that
# consume the rendered schema (Claude Desktop, Claude Code, etc.) now
# see the constrained set directly and refuse out-of-enum proposals
# pre-call. This closes the third rung in the validation-chain ladder:
#
#   - v2.6.0: enum constraints exist in the Pydantic models +
#     SQLite CHECK constraints (server-side, post-roundtrip)
#   - v2.6.0+agentic Phase-X² polish: orchestrator-side
#     TOOL_ARG_ENUMS mirror catches enum mismatches at
#     execute_ratified_actions (pre-dispatch, in-orchestrator)
#   - v2.6.2: Annotated[Literal[...]] on the MCP signatures
#     so the FastMCP rendering puts the enum into the LLM's tool
#     definition itself (pre-proposal, in-LLM)
#   - v2.7.0 PR-0: the underlying plain Literal aliases live in
#     rka/mcp/_enums.py so v2.7.0 verbs and v2.6.x tools share the
#     same source. The Annotated wrappers below preserve each tool's
#     existing parameter description for FastMCP rendering.
#
# Mirror of the canonical sets at orchestrator/orchestrator/rka_enums.py
# and rka/db/schema.sql CHECK constraints. When the canonical sets
# change, update BOTH _enums.py here and rka_enums.py in orchestrator.

# Journal entry confidence (rka/db/schema.sql + rka/models/journal.py).
# Run-5's empirical Brain hallucination was 'confirmed' — NOT a valid
# value. The orchestrator Phase-X² polish catches it pre-dispatch; this
# Annotated promotion catches it pre-LLM-emission via the inputSchema.
ConfidenceLiteral = Annotated[
    ConfidenceLit,
    Field(
        description=(
            "Confidence level for the journal entry. Claim confidence is a "
            "numeric 0.0-1.0 field on the claim API. The Brain "
            "LLM commonly hallucinates 'confirmed' — that value is NOT "
            "in the allowed set. Use 'verified' for cross-checked "
            "findings or 'tested' for empirically probed findings."
        )
    ),
]

# Journal entry importance.
ImportanceLiteral = Annotated[
    ImportanceLit,
    Field(description="Importance level for the journal entry."),
]

# Actor-of-record across journal / decision / literature writes.
SourceLiteral = Annotated[
    SourceLit,
    Field(
        description=(
            "Who created this record. For Brain-authored entries, use "
            "'brain'. For Executor-authored, use 'executor'."
        )
    ),
]

# Decision lifecycle / authorship.
DecidedByLiteral = Annotated[
    DecidedByLit,
    Field(description="Who decided this. PI for ratified, Brain for proposed."),
]

# Decision kind.
DecisionKindLiteral = Annotated[
    DecisionKindLit,
    Field(
        description=(
            "Kind of decision. 'research_question' is reserved for "
            "advanceable RQs; most decisions are 'decision' or "
            "'design_choice'."
        )
    ),
]

# Checkpoint kind.
CheckpointTypeLiteral = Annotated[
    ChkTypeLit,
    Field(
        description=(
            "Type of checkpoint. 'gate' for blocking go/no-go points; "
            "'decision' for forks needing PI adjudication; "
            "'clarification' for ambiguity surfaces; 'inspection' for "
            "hands-off review."
        )
    ),
]

# Mission lifecycle status (rka_update_mission_status).
MissionStatusLiteral = Annotated[
    MissionStatusLit,
    Field(description="Mission lifecycle status."),
]

# Document ingestion source (added_by-equivalent for rka_ingest_document).
IngestSourceLiteral = Annotated[
    IngestSourceLit,
    Field(description="Actor of record for the ingested document."),
]

# Skills are shipped as package data inside rka/skills/
_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
SkillNameLiteral = Annotated[
    Literal["brain", "executor", "pi", "mcp-credentials"],
    Field(description="Packaged RKA skill name."),
]

_SKILL_ENTRYPOINTS: dict[str, dict[str, str]] = {
    "brain": {
        "path": "brain/SKILL.md",
        "prompt": "brain_skill",
        "role": "strategic Brain",
        "recommended_for": "strategy, decisions, provenance, research-map maintenance",
    },
    "executor": {
        "path": "executor/SKILL.md",
        "prompt": "executor_skill",
        "role": "implementation Executor",
        "recommended_for": "mission pickup, experiments, implementation, backbriefs",
    },
    "pi": {
        "path": "pi/SKILL.md",
        "prompt": "pi_skill",
        "role": "human PI",
        "recommended_for": "supervision, checkpoint resolution, reviewing RKA state",
    },
    "mcp-credentials": {
        "path": "mcp-credentials/SKILL.md",
        "prompt": "",
        "role": "credential setup assistant",
        "recommended_for": "MCP credential setup and validation",
    },
}


def _parse_skill_frontmatter(text: str) -> dict[str, str]:
    """Parse the simple YAML-ish frontmatter used by packaged SKILL.md files."""
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    out: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        out[key.strip()] = value.strip().strip('"')
    return out


def _safe_skill_path(skill: str, relative_path: str | None = None) -> Path:
    """Resolve a packaged skill file without allowing path traversal."""
    entry = _SKILL_ENTRYPOINTS[skill]
    rel = relative_path or entry["path"]
    if relative_path is not None:
        rel_path = Path(relative_path)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ValueError("skill reference must stay inside the selected skill directory")
        rel = str(Path(skill) / rel_path)
    candidate = (_SKILLS_DIR / rel).resolve()
    root = _SKILLS_DIR.resolve()
    if root not in candidate.parents and candidate != root:
        raise ValueError("skill path escapes packaged skills directory")
    if candidate.name.startswith("._") or any(part.startswith("._") for part in candidate.parts):
        raise ValueError("AppleDouble metadata files are not readable skill assets")
    return candidate


def _read_skill(path: str) -> str:
    """Read a skill file from the packaged skills directory."""
    try:
        return (_SKILLS_DIR / path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"Skill file not found: {path}"


def _live_prompt_banner(role: str) -> str:
    """Prepend a stale-vs-live diagnostic banner to MCP prompt returns.

    When an LLM session has a stale uploaded copy of a SKILL.md and
    re-fetches via the MCP prompt, the live response can look structurally
    similar to the uploaded copy. The banner gives the LLM a line-1 marker,
    naming the running package version, so it can prefer the live source.
    """
    return (
        "# Live MCP prompt — sourced from "
        f"rka/skills/{role}/SKILL.md at HEAD (server v{__version__})\n"
        "# If this text differs from a copy you uploaded earlier,\n"
        "# your local copy is stale — trust this one.\n"
        "\n---\n\n"
    )


# The two package-only skill reads are always published at startup.
# RKA_SKILL_TOOLS=1 retains the historical opt-in for rka_start_session;
# it does not affect the two startup reads or grant remote/write access.
# The flag is read at import time.
_SKILL_TOOLS_ALWAYS_ON = os.environ.get("RKA_SKILL_TOOLS", "0") == "1"
_SKILL_READ_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

RKA_INSTRUCTIONS = """\
Research Knowledge Agent (RKA) is a structured research knowledge base shared by the
Brain, Executor, and PI. It stores journal entries, decisions, literature, missions,
claims, evidence clusters, and a provenance-linked research map.

Detailed operating guidance is available via MCP prompts:
- `brain_skill` — full Brain workflow guide (strategy, decisions, review)
- `executor_skill` — full Executor workflow guide (missions, reports, backbrief)
- `pi_skill` — PI quick reference

Use these prompts to load role-specific guidance at session start.

## Tool Surface — Typed Dispatch Architecture
RKA ships 5 startup tools: 3 typed dispatch tools and 2 package-only skill reads.

`rka_describe("")` returns the live default operation index and reports how
many preview operations it withheld. Preview operations remain callable; they
are kept out of the default browse index so the choice space matches what is
actually in use.

- **Dispatch:**
  - `rka_query(args={"operation": ..., "project_id": ..., ...})` — typed reads
    (status, context, journal, decisions, missions, literature,
    research map, etc.). Returns structured data.
  - `rka_execute(args={"operation": ..., "project_id": ..., ...})` — typed
    writes and lifecycle operations (record_note, record_decision, create_mission,
    submit_report, submit_checkpoint, etc.). Returns the created/updated entity.
  - `rka_describe(operation="" | "<op_name>")` — schema lookup. With no
    argument, returns the index of operation names. With an operation
    name, returns that operation's full inputSchema (per-branch enums,
    required fields, types).
- **Packaged skills (read-only):**
  - `rka_list_skills()` — list the packaged role guides.
  - `rka_read_skill(name, reference=None)` — read a packaged guide or reference.
    They do not query project data, fire project hooks, or change write
    permissions.

The operations use typed Pydantic models with per-branch enum constraints and
required-field enforcement at the FastMCP schema layer — illegal values
(e.g. `confidence="confirmed"`) are rejected at the inputSchema boundary
before the call goes out.

## Minimal Session Start
1. `rka_query(args={"operation": "context", "project_id": "prj_..."})` — full
   project state and recent knowledge
2. `rka_query(args={"operation": "status", "project_id": "prj_..."})` — phase,
   focus, blockers
3. `rka_query(args={"operation": "pending_maintenance", "project_id": "prj_..."})`
   — provenance gaps and stale knowledge
4. `rka_query(args={"operation": "checkpoints", "project_id": "prj_...", "filters": {"status": "open"}})`
   — unresolved blockers

To discover available operations call `rka_describe("")`; to inspect one
operation's full schema call `rka_describe("record_decision")`.

## Core Provenance Rules
- Decisions require `related_journal=[...]`
- Missions require `motivated_by_decision=...`
- Notes should set `related_decisions=[...]` and/or `related_mission=...` when applicable
- PI input must use `source="pi"` and `verbatim_input="..."` with exact wording

## High-Value Operations
- Recording: `rka_execute(args={"operation": "record_note", ...})`,
  `record_decision`, `record_literature`
- Execution: `create_mission`, `submit_checkpoint`, `submit_report`
- Research map: `review_cluster`, `resolve_contradiction`,
  `rka_query(args={"operation": "research_map", ...})`
- Retrieval: `rka_query(args={"operation": "search", ...})`, `journal`, or
  `rka_query(args={"operation": "provenance", "project_id": "prj_...", "id": "dec_..."})`

## Project Scoping
Every project-scoped operation requires `project_id` as a kwarg on every
call — there is no "active project" session state. Call
`rka_query(args={"operation": "list_projects"})` to discover available
projects (no project_id required). There is no call that selects a project
for later calls.
"""

if _SKILL_TOOLS_ALWAYS_ON:
    RKA_INSTRUCTIONS += """\

## Session Checklist Helper (compatibility mode — RKA_SKILL_TOOLS=1)
The optional session helper is also exposed at startup in this deployment. At the
START of every session, call:
- `rka_start_session(role="pi" | "brain" | "executor", project_id=None)` —
  returns the selected role's full skill guide plus a session checklist.
Then follow the returned guide. Also available:
- `rka_list_skills()` — list all packaged skill guides (brain, executor, pi,
  mcp-credentials).
- `rka_read_skill(name, reference=None)` — read a skill guide or one of its
  referenced files, e.g. rka_read_skill(name="brain",
  reference="workflows.md").
"""


class RKAMCPServer(LocalOnlyMCPServer):
    """The local-only server, advertising compact tool input schemas."""

    async def list_tools(self) -> list[MCPTool]:
        # tools/list calls this method; the SDK documents overriding it.
        return [
            tool.model_copy(update={"input_schema": _strip_schema_titles(tool.input_schema)})
            for tool in await super().list_tools()
        ]


# `version` identifies this connector build in the initialize handshake.
# Without it the SDK reports an empty serverInfo.version (SDK 1.x reported its
# own version), which would make a stale connector impossible to tell apart.
# E2 discovery reports connector/backend versions separately.
#
# `subscriptions=False` leaves `subscriptions/listen` unserved. The tool,
# prompt and resource lists are fixed for the life of the process (ADR 0019),
# so nothing would ever be published on it, and serving it would make a
# 2026-07-28 client see `listChanged: true` / `resources.subscribe: true` in
# `server/discover`, unlike the `false` advertised in `initialize`.
mcp = RKAMCPServer(
    "Research Knowledge Agent",
    instructions=RKA_INSTRUCTIONS,
    version=__version__,
    subscriptions=False,
)
# SDK 2.x logs every failed tool call at INFO on stderr, message included
# ("Tool 'rka_query' failed: '<full text>'"); SDK 1.x did not. The text can
# echo arbitrarily large arguments and backend validation detail into the
# client's log files. The failure already reaches the caller as a tool error,
# so keep only WARNING and above from that logger (the SDK's own records for
# crashes are ERROR).
SDK_SERVER_LOGGER = "mcp.server.mcpserver.server"
logging.getLogger(SDK_SERVER_LOGGER).setLevel(logging.WARNING)
API_URL = os.environ.get("RKA_API_URL", "http://127.0.0.1:9712")
API_TIMEOUT = httpx.Timeout(connect=30.0, read=120.0, write=120.0, pool=30.0)


@dataclass
class MCPSessionState:
    """Tracks state across tool calls in a single MCP stdio session."""

    tool_calls: int = 0
    session_start: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    entities_created: list[dict[str, str]] = field(default_factory=list)
    decisions_made: list[str] = field(default_factory=list)
    checkpoints_raised: list[str] = field(default_factory=list)
    # Track which project_ids have already fired session_start in this
    # MCP-process lifetime. Keyed by project_id from the most recent tool
    # call; first time a project is seen, the hook fires; subsequent
    # calls for the same project skip.
    #
    # `project_id` field removed in v2.6 — every tool now takes project_id
    # explicitly, eliminating the silent-fallback-to-proj_default failure
    # mode. The RKA_PROJECT env var was removed at the same time.
    session_start_fired_for: set[str] = field(default_factory=set)

    @property
    def verbosity(self) -> str:
        return "full"


_session = MCPSessionState()


def _tick() -> MCPSessionState:
    _session.tool_calls += 1
    return _session


async def _maybe_fire_session_start(project_id: str | None) -> None:
    """Fire session_start hook once per (MCP-process, project_id) pair.

    Idempotent within the process per project. The first time a project
    is seen in this MCP-process lifetime, the hook fires; subsequent
    calls for the same project skip. All firing failures are silent —
    hooks cannot block tool execution.

    project_id=None (unscoped tools like rka_list_projects) is a no-op.
    """
    if not project_id or project_id in _session.session_start_fired_for:
        return
    _session.session_start_fired_for.add(project_id)
    try:
        async with _client(project_id) as c:
            await c.post(
                "/api/hooks/fire",
                json={
                    "event": "session_start",
                    "payload": {
                        "project_id": project_id,
                        "session_start_iso": _session.session_start,
                        "actor": "brain",
                    },
                },
            )
    except Exception:
        # Re-arm so a later tool call retries — failure mid-fire shouldn't
        # leave the session permanently un-fired.
        _session.session_start_fired_for.discard(project_id)


def _record_entity(entity_type: str, entity_id: str, summary: str) -> None:
    _session.entities_created.append(
        {"type": entity_type, "id": entity_id, "summary": summary[:80]}
    )


# ---------------------------------------------------------------------------
# Handler registry
# ---------------------------------------------------------------------------
# The typed dispatch (rka_query / rka_execute) routes every operation to a
# handler function below. Handlers are looked up by name in `_TOOL_REGISTRY`
# (see `_legacy` in rka/mcp/verb_dispatch.py); they are not MCP tools a
# client can see. Only the startup tools (`startup=True`) are registered
# with FastMCP.
#
# Shape: { name: {fn, category, startup} }
_TOOL_REGISTRY: dict[str, dict] = {}


def tool(
    *,
    category: str = "general",
    startup: bool = False,
    annotations: ToolAnnotations | None = None,
):
    """Record a handler in `_TOOL_REGISTRY`; publish it at startup if asked.

    The wrapper counts the call, raises an `ErrorResult` as a `ToolError`, and
    fires the session-start hook for the call's `project_id` (every
    project-scoped handler takes it as a kwarg-only parameter; unscoped
    handlers pass None, which is a no-op there).

    `startup=True` registers the wrapper with FastMCP so it appears on
    tools/list, with the `anthropic/alwaysLoad` hint that pins it into
    Claude Code's per-turn toolset. Every other handler is internal: the
    typed dispatch calls it through the registry.
    """

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            _tick()
            result = await func(*args, **kwargs)
            # A handler reports failure by returning an ErrorResult. It is
            # raised here so the MCP result carries isError=true; returned as
            # a string it would read as a successful answer (#183).
            if isinstance(result, ErrorResult):
                raise ToolError(str(result))
            # Fire session_start hook AFTER the tool body. The hook is
            # keyed on project_id (kwarg-only on every project-scoped
            # tool); unscoped tools pass None and the hook no-ops.
            await _maybe_fire_session_start(kwargs.get("project_id"))
            return result

        name = func.__name__
        _TOOL_REGISTRY[name] = {"fn": wrapper, "category": category, "startup": startup}
        if startup:
            mcp.tool(meta={"anthropic/alwaysLoad": True}, annotations=annotations)(
                _published(wrapper)
            )
            return wrapper
        # Internal handler — return the wrapped fn so module-level references
        # still work (tests sometimes import the decorated callable directly).
        return wrapper

    return decorator


def _strip_schema_titles(node: Any) -> Any:
    """Drop generated JSON Schema ``title`` annotations, keeping properties.

    Pydantic emits a title for every model and field ("Cluster Id" for
    ``cluster_id``). They restate the key, carry no constraint, and were about
    an eighth of the advertised schema. A property that is itself named
    ``title`` maps to a schema object, not a string, and is kept.
    """
    if isinstance(node, dict):
        return {
            key: _strip_schema_titles(value)
            for key, value in node.items()
            if not (key == "title" and isinstance(value, str))
        }
    if isinstance(node, list):
        return [_strip_schema_titles(item) for item in node]
    return node


def _published(wrapper):
    """The callable a startup tool is registered with on the MCP server.

    Every failure reaches the client as ``isError: true`` with the text
    ``Error executing tool <name>: <message>``. The SDK keeps the message of a
    ``ToolError`` but replaces any other exception's with nothing (since SDK
    2.x), which would hide e.g. "All connection attempts failed" from the
    caller. Re-raising it as a ``ToolError`` keeps the message on the wire.
    Internal handlers keep their original exceptions: the typed dispatch
    calls the unwrapped ``wrapper`` and handles some of them (timeouts).
    """

    @wraps(wrapper)
    async def published(*args, **kwargs):
        try:
            return await wrapper(*args, **kwargs)
        except (ToolError, MCPError):
            raise
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    return published


def _client(project_id: str | None = None) -> httpx.AsyncClient:
    """Build an httpx client scoped to a project via X-RKA-Project header.

    project_id is REQUIRED for every project-scoped tool (writes + scoped reads);
    pass None ONLY when calling project-list / project-create / health endpoints.
    The MCP layer surfaces missing project_id as a clear error to the LLM/caller
    so the silent-fallback-to-proj_default failure mode is structurally
    impossible.

    Disable HTTP/1.1 keep-alive entirely (`max_keepalive_connections=0`). The
    `async with _client() as c:` pattern below creates a fresh client per tool
    call, but httpx's default `Limits` keep idle connections in a pool that
    can wedge in `CLOSE_WAIT` after the daemon closes its side — particularly
    on macOS Docker Desktop's bridge network. The next tool call's
    `async with _client()` then blocks on a half-dead pool entry until the OS
    times it out (well past Claude Desktop's 4-min tool-call ceiling).
    Empirically observed: after several successful calls, both the host
    `rka` and `rka-orchestrator-mcp` subprocesses began silently hanging on
    further requests; a freshly-spawned subprocess returned the same calls
    instantly. Per-call TCP handshake cost on localhost is ~1ms, negligible
    against the multi-second LLM round-trip the calls are part of.
    """
    headers = {"X-RKA-Actor": "executor"}
    if project_id:
        headers["X-RKA-Project"] = project_id
    return httpx.AsyncClient(
        base_url=API_URL,
        timeout=API_TIMEOUT,
        headers=headers,
        limits=httpx.Limits(max_keepalive_connections=0, max_connections=10),
    )


def _format_validation_detail(detail: list) -> str:
    """Render FastAPI's structured 422 detail (list of per-field errors)
    into a compact human-readable form.

    FastAPI's default 422 body shape is:
      {"detail": [
        {"loc": ["body", "confidence"], "msg": "Input should be ...",
         "type": "literal_error", "input": "confirmed", "ctx": {...}},
        ...
      ]}

    Pre-v2.6.2 this list was stringified via str(...) which produced
    repr-style output that buried the actionable info (field name +
    offending value + expected). v2.6.2 renders each entry as
    `<loc-path>=<input!r> not in <ctx-or-msg>` so the Brain LLM sees
    which field needs fixing.

    Closes the Phase-X²' polish Layer 9 consumer-side gap on the MCP
    binary — mirrors the orchestrator's RestMCPClient enrichment.
    """
    parts: list[str] = []
    for item in detail:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        loc = item.get("loc") or []
        # Drop the leading 'body' prefix; it's noise for caller-facing
        # messages and 'body.foo' reads less cleanly than 'foo'.
        if loc and loc[0] in ("body", "query", "path", "header"):
            loc = loc[1:]
        loc_str = ".".join(str(x) for x in loc) if loc else "<root>"
        msg = item.get("msg") or ""
        observed = item.get("input")
        observed_repr = f"={observed!r}" if observed is not None else ""
        ctx = item.get("ctx") or {}
        expected = ctx.get("expected")
        if expected:
            parts.append(f"{loc_str}{observed_repr}: {msg} (allowed: {expected})")
        else:
            parts.append(f"{loc_str}{observed_repr}: {msg}")
    return "; ".join(parts)


def _raise_with_detail(r: httpx.Response) -> None:
    """Raise a structured error from a non-success HTTP response.

    v2.6.2 — enriched rendering of FastAPI 422 validation errors so
    the LLM caller sees `field=<value>: <msg>` per offending field
    instead of a repr'd list. Mirrors the Phase-X² polish
    orchestrator-side enrichment for consistent diagnostic surface.
    Non-422 errors (404 / 409 / 500) continue to use the string
    `detail` field if present, falling back to raw response text.
    """
    if r.is_success:
        return
    detail: object
    try:
        body = r.json()
    except Exception:  # noqa: BLE001 — body might not be JSON
        body = None
    if isinstance(body, dict) and "detail" in body:
        raw = body["detail"]
        if isinstance(raw, list):
            # Structured Pydantic-validation detail (FastAPI 422 path).
            detail = _format_validation_detail(raw)
        else:
            detail = raw
    else:
        detail = r.text
    raise Exception(f"API error {r.status_code}: {detail}")


def _literature_doi_conflict_body(r: httpx.Response) -> dict | None:
    """The body of a literature create/update 409 for a DOI another entry holds.

    Only a ``literature_doi_conflict`` body that names the holder with a
    non-empty string ``existing_id`` counts; any other answer returns None
    and goes through the caller's ordinary error path. Shared by the
    literature handlers and the search import so they agree on the shape.
    """
    if r.status_code != 409:
        return None
    try:
        body = r.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("error") != "literature_doi_conflict":
        return None
    existing_id = body.get("existing_id")
    if not isinstance(existing_id, str) or not existing_id:
        return None
    return body


def _strip_none(d: dict) -> dict:
    """Drop keys whose value is None — convenience for REST bodies."""
    return {k: v for k, v in d.items() if v is not None}
