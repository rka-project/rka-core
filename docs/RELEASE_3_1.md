# Core 3.1.0: release scope and upgrade notes

Core 3.1.0 removes the legacy MCP tool surface and moves to the MCP Python SDK
2.x. **It is a breaking release for MCP clients that call the removed tools or
set `RKA_LEGACY_TOOLS`.** Clients that already use `rka_query`, `rka_execute`
and `rka_describe` keep working, with three changes to check: failures now
arrive as MCP tool errors, 49 frozen Writer, shelved Agentic and Core-legacy
operations are only available with `RKA_COMPAT_OPERATIONS=1`, and `mission` /
`report` answer JSON when there is nothing to show.
REST gains operations and response codes and removes none.

Core remains local-first: local REST plus STDIO MCP. This release does not
enable remote MCP, change access policy or deploy a shared service.

For the full list of changes see [CHANGELOG.md](../CHANGELOG.md). This document
covers what an operator has to do.

## Who has to change something

| You are | What to do |
|---|---|
| A client that uses `rka_query` / `rka_execute` / `rka_describe` | Reinstall the MCP binary and restart the client. If it read errors out of successful results, read `isError` instead (see below). |
| A client that calls `rka_load_tools`, `rka_help`, a per-operation tool name, or a v2.7.0a2 verb tool (`rka_record_note`, `rka_mission`, …) | Move to the typed operation. Every removed name is mapped in [USER_MANUAL.md](USER_MANUAL.md#removed-per-operation-tool-names-core-31), section "Removed per-operation tool names (Core 3.1)". |
| A deployment that sets `RKA_LEGACY_TOOLS=1` | Remove the variable. It has no effect; the server logs one warning on stderr if it is set. |
| A client that used `rka_export` or `rka_generate_claude_md` over MCP | Use REST: `GET /api/projects/export` and `GET /api/generate-claude-md`. |
| A client that calls an operation outside the Core profile. Besides the manuscript, planning and semantic-patch operations, these are `summarize`, `generate_summary`, `brain_notifications`, `brain_notifications_clear`, `session_digest` (shelved Agentic), `reset_session` (Core-legacy), and `reference_validation_status`, `record_verification_attestation` (frozen Writer): 49 in all, every one listed in `non_stable_inventory` of [`contracts/rka-mcp-v1.json`](../contracts/rka-mcp-v1.json) and summarised in [USER_MANUAL.md](USER_MANUAL.md#chapter-16-mcp-tools-quick-reference) | Start the MCP server with `RKA_COMPAT_OPERATIONS=1`. In 3.0.1 they were advertised by default. Without the switch they are not advertised, and a call is a tool error whose message reads, for example: `Operation 'summarize' is a shelved Agentic operation and is not exposed by the default RKA Core MCP profile. Start the MCP server with RKA_COMPAT_OPERATIONS=1 to call it, or see rka_describe('summarize') for migration guidance.` |
| A client that loaded `rka_start_session` with `rka_load_tools` | Start the MCP server with `RKA_SKILL_TOOLS=1`, which makes it a startup tool; without the switch it is not reachable. Reading skills does not need it (`rka_list_skills`, `rka_read_skill`). |
| A client that matches the text `No active or pending mission.`, `No completed missions.` or `No report found.` | Parse JSON instead; see "Result shapes" below. |
| A REST client | Read "REST changes" below. Nothing was removed. |

## Breaking changes (MCP)

- **Still five startup tools, now fixed for the session.** 3.0.1 started with
  `rka_query`, `rka_execute`, `rka_describe`, `rka_load_tools`, `rka_help`;
  3.1.0 starts with `rka_query`, `rka_execute`, `rka_describe`,
  `rka_list_skills`, `rka_read_skill`. With `RKA_SKILL_TOOLS=1` the list goes
  from eight to six: `rka_load_tools` and `rka_help` go, `rka_start_session`
  stays. The tool list no longer changes during a session and the server no
  longer advertises `tools.listChanged`. See
  [ADR 0019](adr/0019-retire-the-legacy-mcp-tool-surface-in-3.1.md).
- **Removed:** `rka_load_tools`, `rka_help`, `rka_list_tools`, `rka_ask`, the
  seven v2.7.0a2 verb tools, the handlers `rka_export`,
  `rka_generate_claude_md` and `rka_set_project`, and the `RKA_LEGACY_TOOLS`
  switch.
- **No typed operation was removed or renamed.** Some gained optional fields
  (for example execution provenance on missions and reports, `request_id` on
  note creation). Four stable schemas now declare validation the service
  already applied: `journal` and `changelog` `limit` (maximum 200),
  `resolve_contradiction` `claim_actions` (objects with exactly `id` and
  `action`), and `claim_type` in REST `POST /api/literature/process-paper`
  annotations (an enum; unknown values used to reach the database and answer
  500). The changelog's Fixed section describes each.
- **Failures are tool errors.** A handler-level failure used to come back as a
  successful result whose text was a JSON error body. It now returns
  `isError: true` with the text `Error executing tool <name>: ` followed by the
  same JSON body. A client that parsed errors out of a successful result must
  read `isError` instead. Per-item failures inside one batch are still listed
  in a successful result.
- **Default profile advertises Core-owned operations only.** The 49 frozen
  Writer, shelved Agentic and Core-legacy operations need
  `RKA_COMPAT_OPERATIONS=1` (see the table above).

### Result shapes

- `mission` and `report` with nothing to show return a JSON object instead
  of a sentence. 3.0.1 returned the plain text `No active or pending
  mission.` (`mission`), `No completed missions.` or `No report found.`
  (`report`). 3.1.0 returns `{"mission": null, "message": "No active or
  pending mission."}` and `{"report": null, "message": "No completed
  missions."}` / `{"report": null, "message": "No report found."}`.
- Results that used to be a success sentence describing a failure are tool
  errors now (see above), for example an unknown ID prefix in `entity` (3.0.1:
  `Unknown ID prefix '<p>'. Expected: …` as a successful result) and a failed
  Semantic Scholar or arXiv search (`literature_search_failed`).
- A deprecated compatibility operation (only with `RKA_COMPAT_OPERATIONS=1`)
  adds its notice to the result: a JSON object gains a `notices` key, and
  prose gains a trailing `notices: [...]` line. A JSON array is returned
  unchanged.

## MCP SDK 2.x

Core now requires `mcp>=2.3.0,<3` (3.0.1 required `>=1.26.0,<2`). Python 3.11
or newer is required, as before.

What a client sees is the same for `tools/list`, tool results and tool-error
text. The differences are on error and edge paths, for example:

- An unknown JSON-RPC method answers `-32601 Method not found` (was `-32602`).
- A request cancelled by `notifications/cancelled` gets no response.
- `initialize` no longer includes the empty `capabilities.experimental` object.
- `prompts/get` with an unexpected argument fails with the message
  `Error rendering prompt <name>` (code 0) on the `initialize` protocols,
  without the validation detail; on protocol `2026-07-28` the client sees
  `-32603 Internal server error`.
- The server also speaks protocol `2026-07-28`. The SDK 2.x `Client` probes
  for it by default (`mode="auto"`). Tools and results are the same on it;
  `ping` answers `-32601` there, and the MCP log message that accompanies a
  deprecated compatibility operation is not delivered to the SDK's default
  client, while the `notices` entry in the result still is.

The complete list is in the changelog entry "MCP SDK 2.x".

## REST changes

No REST operation was removed. Apart from the `claim_type` enum above, the
contract changes are additive:

- `POST /api/literature` and `PUT /api/literature/{lit_id}` answer **409** when
  the DOI is already held by another entry in the project (was an undeclared
  500). The body names the entry: `error` (`literature_doi_conflict`),
  `detail`, `existing_id`, `doi`. Nothing is written.
- One new stable operation, `GET /api/notes/write-receipts/{request_id}`, and
  an optional `request_id` on note creation for safe retries.
  `GET /api/notes` gains a repeatable `tags` filter.
- New preview operations: `POST /api/graph/claim-verification-pack`,
  `GET /api/projects/overview`, and `POST /api/execution-audits`,
  `GET /api/execution-audits`, `GET /api/execution-audits/{audit_id}`.
  Preview operations may change before they are promoted.

The contract snapshots count 144 stable REST operations (3.0.1: 143) and 89
stable MCP operations (3.0.1: 88); the added one on each side is the journal
write-receipt read. Preview counts are 33 REST (was 28) and 28 MCP (was 22).

Some answers change where a request used to fail with 500 or be accepted
silently, such as `POST /api/clusters/merge` answering 422; see "Fixed" in the
changelog.

## Database migrations

Upgrading from 3.0.1 applies four migrations at first start:

| Migration | Effect |
|---|---|
| 060 | Rebuilds `embedding_index_state` to allow a `partial` status, so a verified subset of vectors stays searchable after a failed backfill. The existing row is copied unchanged. |
| 061 | Adds `journal_write_receipts` for safe retries of journal writes. Rows cannot be updated, and are deleted only by an authorized project deletion. No receipt is backfilled. |
| 062 | Adds six optional execution-provenance columns to `missions` (NULL on existing rows) and an index. |
| 063 | Adds `execution_audits`, append-only (deleted only by an authorized project deletion). |

No record is rewritten or deleted. 061–063 only add tables, columns and an
index. 060 replaces one bookkeeping table and copies its row.

## Upgrade

Follow the [Core 3.0 upgrade runbook](RELEASE_3_0.md#existing-installation-coordinated-upgrade),
substituting **3.1.0** for the target version. In short:

1. Record the old source or image digest and the database path.
2. Stop the API, the worker and every local MCP client of this installation.
3. Back up with `rka backup --output <new-file>` against the explicit database
   path (runbook step 4; for Compose, step 5), and keep the configuration
   files with it.
4. Upgrade API and worker together (`docker compose up -d --build`; `restart`
   does not install new code).
5. Reinstall the MCP binary from the same checkout
   (`uv tool install --force --reinstall .`) and **fully restart each MCP
   client**. A client that keeps the old process running keeps the old tool
   list.
6. Verify:
   - `rka --version` and `GET /api/health` both report `3.1.0`.
   - The client lists exactly five tools (six with `RKA_SKILL_TOOLS=1`).
   - One `rka_execute` and one `rka_query` call succeed. Every operation goes
     inside the `args` object. This pair writes only a new, empty scratch
     project; ask the client to call:

     ```text
     rka_execute  {"args": {"operation": "create_project", "name": "rka-3-1-check"}}
     rka_query    {"args": {"operation": "status", "project_id": "<prj_ id from the answer above>"}}
     ```

     The first answer names the new `prj_` ID; the second starts with
     `## Project: rka-3-1-check`. `rka_query` with
     `{"args": {"operation": "status", "project_id": "<your project>"}}` reads
     an existing project without writing.
   - `rka_describe` with `{"operation": ""}` returns the operation index.

## Rollback

Code rollback is not database rollback. Keep all peers stopped, restore the
**pre-upgrade database and configuration pair** into a separate data directory
or a replacement named volume, and start the pinned 3.0.1 runtime against that
copy. Reinstall the MCP binary from the 3.0.1 checkout as well. Writes made
after the upgrade are not in the backup; rolling back after new writes needs a
recovery plan for them.

Do not run 3.0.1 on a database that 3.1.0 has migrated. 3.0.1 does **not**
refuse such a database: it has no check for newer migrations, starts without
an error, and reads and writes ordinary records while ignoring the 3.1.0
tables and columns. It then misbehaves where 3.1.0 data exists: deleting a
project that holds journal write receipts or execution audits fails with
`FOREIGN KEY constraint failed`, and an embedding index that 3.1.0 left in the
`partial` state is treated as not ready (semantic search off, vector writes
refused) and is not resumed. Restoring the backup is the supported path.

The MCP client configuration itself (command, arguments, environment) does not
need to be reverted: with `RKA_LEGACY_TOOLS` unset 3.0.1 serves its default
surface, and it does not read `RKA_COMPAT_OPERATIONS` (it advertises every
operation). What the client sees is 3.0.1's surface: the operations added in
3.1.0 do not exist, `rka_list_skills` / `rka_read_skill` are startup tools only
with `RKA_SKILL_TOOLS=1` (otherwise loaded with `rka_load_tools`), and handler
failures come back as successful results.

## Validation scope

The release gate is the Core test profile with the contract-snapshot check,
Python lint and format checks and the startup smoke; the wheel smoke on six OS
and Python combinations (Linux, macOS, Windows × 3.11, 3.13); the
historical-upgrade acceptance; the container image build and smoke; the
frontend lint, build and tests; and the Python and frontend dependency audits.

The historical-upgrade acceptance (`scripts/historical_upgrade_smoke.py`)
generates synthetic databases with the pinned 2.8.1, pre-split 2.9.0 and 3.0.1
(tag `v3.0.1`) code and upgrades each to this tree. The 3.0.1 fixture also
holds a mission with an accepted report, a dependent pending mission and a
failed embedding-index generation with an error message, so migrations
060–063 run on populated tables. For each baseline the check requires the
old rows unchanged (including the index-state row 060 copies), the new mission
columns NULL, the receipt and audit tables present and empty with their
triggers, the upgraded schema equal to a fresh database's after its second
startup, a second startup that changes nothing, a knowledge-pack round trip,
and the restored pre-upgrade backup reopening unchanged under the old runtime.
v3.0.0 is not a separate baseline: it has the same migrations as 3.0.1.

Not covered by the gate:

- **No real MCP client was exercised.** The tool surface, the SDK migration and
  the split of the MCP server were verified with the SDK's own client, in
  process and over stdio against a spawned `rka mcp`, not with Claude Desktop,
  Claude Code or Codex. Do step 6 with the client you use before relying on
  the release.
- Protocol `2026-07-28` is tested with the SDK's in-process client only.
- The arXiv query fix (field prefixes, date ranges) is tested against the
  encoded request URL, not against arXiv.

Use only an image digest reported by the successful container publication
workflow. The existence of a release or tag does not prove an image is ready.

## Known limits

- DOI matching is exact. `10.1000/ABC`, `10.1000/abc` and
  `https://doi.org/10.1000/abc` are still three records in one project (#269).
- `search_semantic_scholar`, `search_arxiv`, the claim verification pack, the
  portfolio overview and execution audits are preview operations.
- The compatibility operation `session_digest` (shelved Agentic profile, only
  with `RKA_COMPAT_OPERATIONS=1`) fails with the tool error
  `'MCPSessionState' object has no attribute 'project_id'`. It reads a session
  field that v2.6.0 removed, so it has failed in every release since v2.6.0,
  first as the `rka_session_digest` tool and from v2.7 also as the
  `session_digest` operation, available by default through 3.0.1. Through
  v2.5.11 the field existed. It is not fixed here.
- Frontend major upgrades (`@xyflow/react` 13, `lucide-react` 1.x, `globals`
  17) are not part of this release.

## Remaining scope

Remote execution policy stays deferred. Removal of the frozen Writer code is
inventoried in [WRITER_COMPATIBILITY_INVENTORY.md](WRITER_COMPATIBILITY_INVENTORY.md)
and not scheduled.
