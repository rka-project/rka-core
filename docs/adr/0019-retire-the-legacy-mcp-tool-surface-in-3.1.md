# ADR 0019: Retire the legacy MCP tool surface in Core 3.1

- **Status:** Accepted
- **Date:** 2026-12-08
- **Issue:** #182

## Context

Three MCP surfaces coexist in `rka/mcp/server.py`: the per-operation tools of
v2.6, the seven "verb" tools of v2.7.0a2, and the typed dispatch
(`rka_query` / `rka_execute` / `rka_describe`) that is the supported surface
since v2.7.0.

The removal criterion for the older surfaces was a call rate: under 5% per
week for three consecutive weeks, measured from the orchestrator's workflow
cache. The orchestrator was shelved by
[ADR 0013](0013-shelve-agentic-and-focus-core-writer.md). Nothing measures
that rate any more, so the criterion can never be met and the old surfaces
would stay forever.

A count taken on `main` shows what is actually removable:

| Registered tools | Count | Role |
|---|---|---|
| Startup tools | 7 | `rka_query`, `rka_execute`, `rka_describe`, `rka_load_tools`, `rka_help`, `rka_list_skills`, `rka_read_skill` |
| Handlers called by the typed dispatch | 165 | The implementation behind `rka_query` / `rka_execute`. They are registered as deferred tools as well. |
| Reached by no dispatch path | 12 | The seven v2.7.0a2 verbs, `rka_ask`, `rka_list_tools`, and others |

The 165 handlers are not legacy code. What is legacy is the ability to load
them one by one as separate tools (`rka_load_tools`, `RKA_LEGACY_TOOLS=1`),
together with the 12 tools nothing calls and two superseded dispatch bodies
kept for the `RKA_LEGACY_TOOLS=1` path.

## Decision

1. **The criterion is a version.** The legacy MCP tool surface is removed in
   Core 3.1. No telemetry threshold applies.
2. **Removed in 3.1:**
   - the `RKA_LEGACY_TOOLS` switch and every code path behind it;
   - the tools no dispatch path reaches, including the v2.7.0a2 verbs;
   - the superseded untyped bodies of `rka_query` and `rka_execute`;
   - `rka_load_tools` and `rka_help`. With nothing left to load, they have no
     function.
3. **The startup surface becomes five tools:** `rka_query`, `rka_execute`,
   `rka_describe`, `rka_list_skills`, `rka_read_skill`. This removes two
   entries from `transport_tools` in `rka-mcp/v1`. It is a deliberate contract
   change, recorded in the snapshot and the changelog of 3.1.
4. **The handlers stay.** They become plain functions the dispatch calls.
   They are no longer registered as tools a client can load.
5. **Typed operations are unaffected.** No operation of `rka_query` or
   `rka_execute` is removed or renamed by this decision.
6. **Frozen Writer code is not scheduled here.** It is inventoried in
   [`docs/WRITER_COMPATIBILITY_INVENTORY.md`](../WRITER_COMPATIBILITY_INVENTORY.md).
   Its removal needs its own decision, after the export path in
   [`docs/LEGACY_WRITER_EXPORT.md`](../LEGACY_WRITER_EXPORT.md) has been used
   on real data.

## Consequences

- A client that loads per-operation tools with `rka_load_tools`, or starts the
  server with `RKA_LEGACY_TOOLS=1`, must move to `rka_query` / `rka_execute`
  before upgrading to 3.1. Every such tool has a typed operation; the mapping
  is in `docs/USER_MANUAL.md`.
- In the default profile, the frozen Writer and shelved Agentic operations
  could still be reached by loading their handler with `rka_load_tools`. After
  3.1 the only MCP path to them is `RKA_COMPAT_OPERATIONS=1`. REST is
  unchanged.
- Once this lands on `main`, `main` can no longer be released as a 3.0.x
  patch. The next release is 3.1.
- The deferred-tool mechanism is the main user of private attributes of the
  MCP SDK (`_tool_manager`, `_mcp_server`). Removing it first makes the SDK 2.x
  migration (#242) smaller.
- `rka/mcp/server.py` is split by domain afterwards, with no behaviour change.
  The target is under 3,000 lines.

### Correction (2026-12-08)

The first consequence above says every tool removed with `rka_load_tools`
has a typed operation. Implementation found five handlers that no typed
operation reached:

- Semantic Scholar and arXiv search (`rka_search_semantic_scholar`,
  `rka_search_arxiv`) gained the typed operations `search_semantic_scholar`
  and `search_arxiv` under `rka_execute` in the same release, so literature
  search keeps an MCP path.
- `rka_export`, `rka_generate_claude_md` and the no-op `rka_set_project`
  were removed without an MCP replacement. `rka_export` only reformatted
  existing reads; the same content comes from the `status`,
  `decision_tree`, `graph_mermaid` and `literature` queries, and a whole
  project exports over REST as a knowledge pack (`GET /api/projects/export`).
  CLAUDE.md generation remains on REST (`GET /api/generate-claude-md`).
  `project_id` on every call replaced `rka_set_project` in v2.6.

Every remaining handler is now a startup tool or reached by a typed
operation, and `tests/test_mcp/test_handler_reachability.py` keeps it so.
