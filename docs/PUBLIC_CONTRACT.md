# RKA Core public contract

RKA Core exposes versioned REST and MCP contracts for clients that do not
import Core models, services, or database code. The discovery endpoint is
`GET /api/capabilities`; clients should require `rka-core/v1` before starting
a workflow. The reviewable baselines are checked into
`contracts/rka-rest-v1.openapi.json` and `contracts/rka-mcp-v1.json`.

## Stable, preview, and compatibility surfaces

The initial `rka-rest/v1` baseline contains 133 stable Core operations. The
initial `rka-mcp/v1` baseline contained 81 stable typed operations behind five
transport tools: `rka_query`, `rka_execute`, `rka_describe`, `rka_load_tools`
and `rka_help`. Those five were the released startup surface through Core
3.0.1. After 3.0.1, `main` added the package-only skill reads to it (seven
tools); that state was never released, because Core 3.1 then removed
`rka_load_tools` and `rka_help`.

Since Core 3.1 the snapshot describes a default stdio profile with five
transport tools: the three dispatch tools plus the package-only skill reads
`rka_list_skills` and `rka_read_skill`. The optional `rka_start_session`
helper is disabled while the snapshot is generated and remains outside
`rka-mcp/v1`. Before Core 3.1 the snapshot also froze the transport schemas of
`rka_load_tools` and `rka_help`; see [Removed in 3.1](#removed-in-31).

Product ownership and usage readiness are different dimensions. The current
runtime also exposes 33 REST and 28 MCP Core-owned preview operations. They are
listed in each snapshot so their boundary cannot drift silently, but they do
not receive the v1 stability promise. Frozen Writer operations, shelved
Agentic operations, and Core-legacy summary/session operations are likewise
inventoried but excluded from the stable Core contract.

The default stdio profile advertises only Core-owned operations in the
`rka_query` / `rka_execute` input schemas: the stable and preview Core
operations. Frozen Writer, shelved Agentic and Core-legacy operations stay in
the inventory but are not exposed unless the MCP server is started with
`RKA_COMPAT_OPERATIONS=1`, which restores the full unions. Calling one in the
default profile returns a tool error naming that switch. The profile governs
what the two dispatch tools advertise and accept; it is the only MCP path to
those operations. REST is unchanged. This does not change
any stable Core operation. Generated JSON Schema `title` annotations are
omitted from tool input schemas; they carried no constraint. The compact
`tools/list` payload for the startup tools is held under a byte budget by
test.

Missions and reports carry optional execution provenance (who ran the work,
from which commit and workspace, which experiment it carries out, and which
runs, observations and artifacts a report produced). These fields are recorded
metadata; Core does not dispatch, resume or supervise an executor. A reference
to an experiment, run, observation or artifact that is not in the project
rejects the write (`400` on mission create, `422` on update and on report
submission) and leaves the mission unchanged. `executor_target` is free text.

Execution audits are preview. They are append-only: the database rejects an
update or a delete outside project deletion. Mission, run and observation reads
gain an `audit` object whose `status` is `unverified` when no audit exists.

`portfolio_overview` (`GET /api/projects/overview`) is unscoped and preview. It
returns counts of open work per project and never record contents.

`claim_verification_pack` (`POST /api/graph/claim-verification-pack`) is
preview and read-only. For the selected claims it returns the claim text and
review state, the current scope contract, reviewed evidence with observations,
evidence locators, runs and their audit state, contradicting claims, open
review flags, and warnings. It reports what is recorded: it does not judge a
claim and it does not write prose.

A fired hook appends a `hook_triggered` event to the project's change ledger
and is read with `changes_since` (`entity_type` `hook_trigger`). Delivery is
pull-based on the caller's cursor; nothing is dispatched. The ledger is
append-only, so these events cannot be cleared: a consumer advances its
cursor instead, and a frequently firing hook adds one permanent row per fire. The shelved
`brain_notifications` queue is no longer written, and its existing rows and
its unsupported read and clear operations are left as they were.

An intentional additive change, such as a new optional response field or a
new operation, may update a v1 snapshot after review. Removing or renaming an
operation or field, adding a required input, narrowing an enum/type, changing
response status or shape, or changing project-scoping semantics requires a new
contract version unless an explicitly reviewed compatibility plan preserves
existing clients.

## Removed in 3.1

[ADR 0019](adr/0019-retire-the-legacy-mcp-tool-surface-in-3.1.md) removed the
legacy MCP tool surface in Core 3.1. This is a deliberate change to
`rka-mcp/v1`, recorded in the snapshot:

- `rka_load_tools` and `rka_help` left `transport_tools`; the startup surface
  is five tools, and the tool list no longer changes during a session (the
  server does not advertise `tools.listChanged`).
- `RKA_LEGACY_TOOLS` was removed, with the v2.7.0a2 verb tools it restored
  (`rka_record_note`, `rka_record_decision`, `rka_record_literature`,
  `rka_mission`, `rka_checkpoint`, `rka_review`, `rka_session`), and
  `rka_ask` and `rka_list_tools`.
- The per-operation handlers behind `rka_query` / `rka_execute` are no longer
  loadable as separate tools. The old names are mapped to typed operations in
  [`USER_MANUAL.md`](USER_MANUAL.md#removed-per-operation-tool-names-core-31).
  Semantic Scholar and arXiv search, which had no typed operation, gained the
  preview operations `search_semantic_scholar` and `search_arxiv` under
  `rka_execute`. `rka_export`, `rka_generate_claude_md` and the no-op
  `rka_set_project` were removed without an MCP replacement: export only
  reformatted the `status`, `decision_tree`, `graph_mermaid` and `literature`
  reads, a whole project exports as a knowledge pack over REST
  (`GET /api/projects/export`), and CLAUDE.md generation remains on REST
  (`GET /api/generate-claude-md`). Every handler that remains is a startup
  tool or reached by a typed operation, and a test keeps it so. See the
  correction in ADR 0019.
- With `rka_load_tools` gone, the frozen Writer and shelved Agentic operations
  are reachable over MCP only with `RKA_COMPAT_OPERATIONS=1`.

No typed operation of `rka_query` or `rka_execute` was removed or renamed;
two were added (above).
Frozen Writer operations are not affected; see
[`WRITER_COMPATIBILITY_INVENTORY.md`](WRITER_COMPATIBILITY_INVENTORY.md).

## MCP results: errors, notices and formats

Result bodies are not part of the `rka-mcp/v1` input snapshot. These rules
hold for every tool.

- **A failure is a tool error.** The MCP result has `isError: true`. Its text
  starts with the SDK's prefix `Error executing tool <name>: `, followed by a
  JSON object with an `error` code and usually a `message`, or by a line
  `API error <status>: <detail>` relayed from the backend. To read the code,
  parse from the first `{`. A caller checks `isError`; it never has to look
  for `{"error": ...}` inside a successful result. This covers missing or
  conflicting arguments found by the dispatcher, an unknown operation,
  skill file or id prefix, a rejected decision step, a backend 4xx or 5xx, a
  client timeout (`api_timeout`), and a review or cluster write that did not
  fully apply. `tests/test_mcp/test_result_formats.py` rejects any handler in
  `rka/mcp` that returns `{"error": ...}` as a result. A call to a tool that
  does not exist (such as the removed `rka_load_tools`) is also a tool error,
  but the SDK answers it before any tool runs, with the plain text
  `Unknown tool: <name>`: no prefix and no JSON body.
- **Known exception: per-item failures inside one batch.** `import_bibtex`,
  `batch_import`, `bulk_update` and `bootstrap_workspace` report a successful
  result that lists the items that failed, and the two external literature
  searches report an unreachable service as text. `health` reports an
  unhealthy backend as a successful status document.
- **A successful result has a declared format.** `rka_describe("<operation>")`
  returns `result_format`: `json` parses with `json.loads` into an object or
  an array; `text` is Markdown prose for reading. Operations Core does not own
  report `unspecified`. The declaration is checked against live calls in
  `tests/test_mcp/test_result_formats.py`, using each operation's published
  example on one seeded project plus the empty cases of `mission` and
  `report`. An empty read of a `text` operation ("No claims found matching
  filters.") is a successful `text` result, not an error.
- **A notice travels in the result.** Calling a deprecated compatibility
  operation attaches the compatibility notice to the result: a JSON object
  gains a `notices` array, and prose gets a final line
  `notices: <json array>`. A JSON array result is returned unchanged, so
  existing callers that parse it keep working; for those the notice is only
  the MCP log message, which most clients do not show to the model, and
  which a connection negotiated at protocol 2026-07-28 does not carry. The
  log message is best effort: failing to send it never fails the call.

## Project scope

Every project-scoped REST request must explicitly send either the
`X-RKA-Project` header or the `project_id` query parameter. Every
project-scoped MCP operation must explicitly include `project_id`. There is no
active-project or default-project fallback. Unscoped discovery and lifecycle
operations, including capabilities, health, project listing, and project
creation, are the exceptions declared by their schemas.

The server validates that the selected project exists before a scoped
operation runs. A missing scope returns 422; an unknown project returns 404.
Clients must keep one project ID pinned through a logical workflow rather than
relying on session state.

## Revisions, hashes, and cursors

Revision and hash fields are not universal properties of every Core record.
Clients may depend on them only where the endpoint schema declares them. For
example, claim-scope writes use `expected_revision`; a stale revision returns
409, and the resulting scope version records `revision` and
`claim_content_hash`. Experiment plans and evidence/artifact records have
their own declared revision or content-hash fields.

`GET /api/changes?cursor=...` returns a project-scoped synchronization cursor.
That cursor orders the change feed; it is not an entity revision and must not
be used as an optimistic-lock value. Knowledge-pack manifests and future
export contracts may define additional checksums independently.

## Retry and idempotency expectations

Core does not currently implement a general `Idempotency-Key` header. Retry
behavior is therefore operation-specific:

- Reads are safe to retry.
- Claim-to-cluster `member_of` edge creation uses a natural key and returns the
  existing edge when repeated. Artifact registration is content-addressed
  within a project. These writes are safe to repeat with identical inputs.
- Revision-guarded writes must reuse the revision they actually read. A stale
  write fails with 409 and requires a new read and an explicit reconciliation;
  it must not be silently replayed against the newer revision.
- Journal creation with an explicit `request_id` uses the recovery contract
  below. Omitting/nulling that field retains the existing non-idempotent write.
- Other create operations, including unkeyed journal entries, decisions,
  literature (except that a repeated DOI is refused; see below), missions,
  projects, and most other POST requests, are not
  covered by a generic idempotency promise. After a timeout or lost response,
  query the relevant public read/change surface and reconcile before deciding
  whether to create again. Blind retry can create a second record.

These rules describe the current implementation. The architectural goal that
all retriable writes eventually accept an idempotency key is not yet a public
Core v1 guarantee.

### Literature DOI conflicts

A DOI is unique within a project. `POST /api/literature` with a DOI that
another entry in the project already holds, and `PUT /api/literature/{lit_id}`
changing `doi` to such a DOI, answer `409` with a `LiteratureDoiConflict`
body: `error` (`literature_doi_conflict`), `detail` (a sentence), and
`existing_id` and `doi`, so a client can open or update the existing entry
without parsing `detail`. Nothing is written. Since #269 DOIs match in any
spelling: surrounding whitespace, ASCII letter case and a `https://doi.org/`,
`http://doi.org/`, `https://dx.doi.org/`, `http://dx.doi.org/` (or the same
host without a scheme) or `doi:` prefix are ignored. `doi` in the body is the
DOI as submitted; the entry keeps the spelling it was stored with. A DOI
that is empty once normalised (`""`, `doi:`) conflicts only with the same
stored spelling. Entries
that already shared a DOI in different spellings before the upgrade are kept
and listed by pending maintenance as `literature_doi_collisions`; Core does
not merge or delete them.
The same DOI in another project, and any number of entries without a DOI, are
accepted. Both stable operations gained the declared `409` additively in 3.1;
before, the same request answered an undeclared `500`, so no client could
depend on it. A retried create with a DOI whose first attempt was committed
now reads as this `409`, naming the entry it created. MCP `record_literature` and
`update_literature` report it as the tool error `literature_doi_conflict`
with the same `existing_id` and `doi`; the two literature searches report
such a paper as already in the library, not as a failure.

### Journal creation recovery

`POST /api/notes` and MCP `record_note` accept an optional `request_id`:
1–128 ASCII characters, starting with a letter/digit and containing only
letters, digits, `.`, `_`, `:`, or `-`. Generate a fresh unpredictable key for
each intended creation and persist it with the exact payload **before** sending.
The identity is `(database, project_id, record_note, request_id)`, not content
alone; explicitly pin the project. This covers a single note/log/directive,
not document splitting or a general `Idempotency-Key` header.

The same key and validated intent return the **original creation snapshot**.
The REST response remains `201` with the existing `JournalEntry` shape on
both first write and replay; MCP says `Acknowledged` for keyed writes. No
second journal, link, supersession update, event, audit, hook dispatch or
embedding job is produced by a committed retry. Different intent under that
key returns `409`. Validation failures and rolled-back transactions reserve
no key. Independent connections serialize the key check and creation through
the existing database write transaction.

Recover an uncertain result with
`GET /api/notes/write-receipts/{request_id}` or
`rka_query(args={"operation":"note_write_receipt", "project_id":"prj_...",
"request_id":"note-recovery-1"})`. The immutable receipt contains the project,
request and journal IDs, creation time, declared execution actor,
`hash_version`, `request_hash`, `content_sha256`, `verbatim_input_sha256`, and
the initial `entry`. Null original text has a null hash; empty text hashes
as empty UTF-8. Text whitespace, line endings and Unicode are not rewritten.

`journal-create-v1` hashes the UTF-8 encoding of sorted-key, compact JSON
(`ensure_ascii=False`, separators `,` and `:`) with this envelope:
`{"version":"journal-create-v1", "project_id":..., "actor":...,
"payload":...}`. Payload is the validated `JournalEntryCreate` with all
defaults and without `request_id`; legacy type aliases and raw-capture
originals are normalized before hashing. Arrays retain their order and
explicit null differs from an empty array. Actor is the validated execution
actor (source by default); `actor_basis=caller_asserted` is not authentication.
Body and original hashes separately use their exact UTF-8 bytes. The contract
does not claim equivalent requests based merely on similar prose.

After a timeout, read the receipt and compare its project, text/hashes, original
and intended relationships. Only then may a client mark its own item synced.
Read the returned journal ID separately for **current** content, attribution,
lifecycle and enrichment status: the snapshot intentionally does not follow
edits, corrections, retractions, supersession, or completed embedding jobs.
A receipt proves a committed write, not successful vector indexing or that a
research finding is true. `404` means no visible committed receipt in this
project, not proof that another request is not still in flight. Reuse the
same key and unchanged payload when retrying; do not create a new key merely
because a response was lost.

Receipts survive process restarts and are kept with the database, not exported
or imported in knowledge packs. Packs can remap IDs/content and therefore do
not transfer retry identity. Back up the database to preserve this ledger;
restoring an older backup also restores its earlier receipt horizon. Do not
blindly replay an old client queue into a restored, cloned or different store.
Deleting a single journal does not remove its receipt or free its key: the
initial body and original remain in that historical acknowledgement, and
replay never recreates the deleted entity. Explicit project deletion removes
that project's receipts through the existing deletion-authorization path.
There is no new purge endpoint or automatic retention cleanup.

Older backends reject the new field; clients must not strip the key and retry
as an unkeyed create. Discover support in the input schema / operation index,
or report the rejection and reconcile manually. Migration 061 is additive and
does not fabricate receipts for earlier writes. A local client outbox and
repairing real pending records are separate, explicitly authorized workflows.

## Read diagnostics and pagination

Claim-edge writes reject missing or foreign claim/cluster references with the
existing scoped validation error contract (422), rather than an unhandled 500.
MCP cluster creation/assignment preserves its successful text responses. A
failed membership or follow-up synthesis update instead returns a tool error
(`isError=true`) containing JSON diagnostics: the cluster ID, whether this call
created it, acknowledged claim IDs, per-request outcomes and errors, and retry
guidance. These multi-request workflows are not atomic: an error does not undo
an acknowledged cluster or edge. Transport failures and server errors may have
committed; reconcile the reported cluster and memberships before retrying and
never blindly repeat cluster creation. A transport failure stops later
membership requests and labels them `not_attempted`.

Mission reads retain corrupt stored report text unchanged, return `report:null`
with a `report_parse_error` entry in `consistency_warnings`, and log the affected
mission/project IDs without the private report body. An absent report remains
distinct from an unreadable stored report. These diagnostics do not authorize
data repair or imply that a complete mission's report was successfully read.
`GET /api/missions/{id}/report` follows the same classification: an absent
report is `200 null`, an unreadable stored report is `409` with the
`report_parse_error` text, never `500`. An empty stored string is unreadable on
both paths.

MCP `review_cluster`, `review_claims` and `resolve_contradiction` follow the
cluster rule above. They are multi-request and not atomic. Any request that is
not acknowledged returns a tool error (`isError=true`) with JSON diagnostics:
per-request outcomes, the IDs already written, and retry guidance. A transport
failure stops later writes and labels them `not_attempted`. `review_claims`
and `resolve_contradiction` reject invalid input before the first write.
`resolve_contradiction` closes review items only after every requested claim
action was acknowledged, because a closed item cannot be reopened; on a failed
claim action the contradiction flag stays pending. Successful text responses
are unchanged.

`resolve_contradiction.claim_actions` is a list of `{id, action}` with `action`
in `reject` / `keep` / `reframe`. Only `reject` writes; it marks the claim
stale. The earlier documentation named `retire` / `demote`, which no
implementation ever accepted, and any `claim_actions` value failed; the schema
now states the behaviour that exists. All pending `potential_contradiction`
review items for the cluster are resolved, across pages.

`GET /api/maintenance` and `pending_maintenance` accept `limit` (1–200,
default 50) and `offset` (non-negative, default 0). Pagination applies
independently to each category, with deterministic ordering for an unchanged
database. Re-read from offset 0 if records change while paging; this is not a
snapshot cursor and should not be used while automatically repairing rows.

- `total_items` counts **issue occurrences**, not unique entities, and uses
  the same count source as `/api/maintenance/summary` regardless of page size.
- Each category retains `count` as its total and adds `category_total`,
  `returned_count`, `limit`, `offset`, `has_more`, and `next_offset`.
  Lifecycle dependency occurrences are directive/decision pairs; `ids` is
  deduplicated within their page and `candidates` retains every pair.
- Existing advisory selection limits remain explicit: gate review selects at
  most 10 missions; lifecycle review selects at most 100 dependency pairs.
  These are policy-bounded advisory totals, not exhaustive audits. The ordinary
  SQL categories use full counts. `advisory_limits` documents the distinction.
- The manifest and summary label `scope=project` and the requested project ID.
  Estimated tool calls refer to the counted backlog, not the page. An item is
  a review suggestion, not proof that a claim is missing or authority to
  manufacture claims, edit attribution, or delete content.

For older backends, MCP retains the default legacy read and warns that totals
may be capped. A non-default page without response pagination metadata is
reported as unsupported rather than silently returning the wrong page.

Integrity findings carry `scope=project` with their project ID, or
`scope=database` for database-wide index/stranded-entity checks. The latter
retain their existing diagnostic sampling and mark `count_is_exact=false`
(except the count of unreadable index tables). These findings do not assert
that content belongs to the requested project, nor authorize recovery/purge.

MCP status/search/context distinguish embedding availability from index
coverage, consuming optional `index_status`/`warning` capability fields when
the backend supplies them. Discovery failure means **unknown**, not FTS-only.
Backends without index metadata do not confirm complete coverage; this change
does not add or migrate the partial-index storage implementation.

Journal/changelog typed input schemas and discovery expose the REST limit
maximum of 200; the existing default/null and lower-bound behavior is retained.
An over-limit request fails earlier, before HTTP, rather than reaching REST's
existing 422 response. Journal listings mark bodies longer than 500 characters
as truncated and identify the project-scoped `entity` read. A full changelog
page does not establish completeness; use `changes_since` for cursor paging.

`GET /api/notes` filters by `type`, `phase`, `confidence`, `importance`,
`source`, `status`, `since`, and a repeatable `tags` query parameter
(`?tags=a&tags=b`). An entry matches `tags` only when it carries every listed
tag; the match is project-scoped and case-insensitive like tag storage. The
MCP `journal` operation forwards `filters.source` and `filters.tags` to the
same parameters. Through Core 3.0.1 both filters were accepted by the MCP
schema and silently dropped before the request, so a caller received the
unfiltered listing; an unfiltered result from an older backend is therefore
not evidence that no entry carries the tag.

## Reviewing and updating snapshots

Run the read-only check locally with:

```bash
python scripts/update_contract_snapshots.py
```

For an intentional contract change, regenerate both baselines with:

```bash
python scripts/update_contract_snapshots.py --write
```

The pull request must explain the semantic change and include the readable
JSON diff. CI runs the check independently and fails if runtime schemas and the
checked-in snapshots differ. Prose-only schema descriptions, examples, build
timestamps, and package patch versions are removed from the baseline so the
diff remains focused on wire behavior.

Knowledge Pack format v8 also transports immutable `src_` registered-source
envelopes, `sad_` explicit admissions, and the exact artifact bytes they hash.
Import fails closed when the source manifest, artifact hash, candidate revision,
canonical target, or provenance edge does not agree. Source registration alone
never grants canonical journal/claim/decision status.
