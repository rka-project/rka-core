# Research evidence for manuscript revisions

Core owns durable research records, their provenance and their lifecycle.
Writer owns each manuscript's use of that evidence. The proposed file
exchange `rka.revision-handoff/1` lives in
`rka-project/rka-writer:docs/contracts/revision-handoff-v1/README.md`.
Its messages are local to the writing workflow. They add no Core endpoints,
tables or dependencies. [Writer ADR 0009](https://github.com/rka-project/rka-writer/pull/9)
sets the revision-first direction. This page describes the boundary for clients of Core 3.1.

## Who can decide what

| Owner | Record or action |
|---|---|
| Proposal Desk | Who requested a change, its source, conflicts, clarification and delivery. A request does not approve a scientific claim. |
| Core | The claim, scope, source, evidence assessment and research decision. The researcher decides what to assert in the manuscript. |
| Writer | Approved meaning, selected evidence uses, term locks, sentence intents, version bindings and the author's disposition of findings. |
| Fu Research Suite | Local edit previews and checks against a frozen input. A passing check cannot authorize a change. |
| review-academic-writing | Independent reader observations and meaning audits. [Reviewer #11](https://github.com/rka-project/review-academic-writing/issues/11) proposes cross-round findings and a stop recommendation. |
| Git or Overleaf | Actual document bytes and versions. A local candidate can differ from the shared draft. |

## Bind a claim to a revision

1. Discover the [public contract](PUBLIC_CONTRACT.md) with
   `rka_query(args={"operation":"capabilities"})` or `GET /api/capabilities`.
   Select the exact project with `list_projects` or `GET /api/projects`.
   The envelope's `project_id` identifies the writing workspace. Use
   `core_project_id` as the MCP argument `project_id` or REST header
   `X-RKA-Project` on every scoped read. If that binding is absent, stay
   local. Never substitute a workspace ID for the Core project ID.
2. Resolve the selected records directly. Search results and pinned notes
   are leads. Check project and entity identity before using any result.

   | Read | MCP `rka_query` operation and inputs | REST | Contract |
   |---|---|---|---|
   | Claim or decision | `entity` with `id` | `GET /api/claims/{claim_id}` or `GET /api/decisions/{dec_id}` | Stable |
   | Scope history | `claim_scope` with `id` | `GET /api/claims/{claim_id}/scope` | Preview |
   | Recorded support, locators, audit state and warnings | `claim_verification_pack` with `claim_ids` | `POST /api/graph/claim-verification-pack` | Preview, read-only |
   | Change page | `changes_since` with `cursor`, `limit` | `GET /api/changes` with the same parameters | Stable |

3. In Writer's `admission` message, every `payload.core_bindings[]` entry
   carries the `entity_id`, exact `locator` and `snapshot_sha256` of the
   saved scoped response bytes. Preserve those bytes privately. Hash them
   before parsing or reformatting. Any binding requires `core_project_id`.
   For a `clm_` ID also include its positive `scope_revision`. A missing
   scope or revision zero cannot supply that binding. Keep the retrieval
   time, source identity, relation to the sentence and review basis in
   Writer's own record. Neither a digest nor a scope revision proves that a
   record is still current.
4. Inspect `scope_readiness`, the reviewed conditions and exclusions in
   `scope_contract`, `currentness`, `stale`, `contradicted` and
   `evidence_status` separately. A claim's `verified` flag covers extraction
   fidelity only. Check what the source actually supports. If preview reads
   are unavailable, truncated or missing requested records, verify the
   necessary fields from direct reads or leave the affected use unresolved.

## Keep a handoff current

Check the source journal with `GET /api/notes/{id}` as well as the claim.
A scope can remain reviewed after its source is superseded. The claim can
then report a ready scope and a stale evidence basis at the same time.
Preserve both observations and revisit the affected use. Check the
[handover summary](CURRENTNESS.md#handover-and-automatic-context) for later
activity before treating a status or pinned note as guidance.

When importing a knowledge pack to a new project, `include_id_map=true`
on the multipart import request returns an optional `id_map` in the initial
202 response. It covers restored entity IDs. Save it privately if external
references need reconciliation. Import polling omits the mapping. Resolve
each replacement ID and verify the new project, source, content and scope
before proposing a new reference in Writer. Existing authorizations remain
bound to their original versions.

Follow a superseded decision's `superseded_by` chain to an active decision.
A missing link, cycle or other terminal status leaves the proposed use open.
Do not treat a pinned summary as a current standing rule.
[Core #284](https://github.com/rka-project/rka-core/issues/284) proposes
stronger standing-rule and handover support.

Persist the project's `next_cursor` after processing each change page and
continue while `has_more` is true. Changes identify records to inspect.
Re-read relevant records before relying on them, even after an empty page.
If the scope or decision changes, preserve the prior binding and human edits,
then return the affected uses to Writer for impact review. A new binding
requires reconciliation. The frozen Core manuscript routes play no role.

The exchange never writes to Core automatically. Keep drafts, raw messages,
review findings and routine wording changes in their respective workspaces.
Only a separately authorized, durable research update goes through a supported
write operation with an exact preview, provenance and read-back. Preserve
[PI attribution](JOURNAL_ATTRIBUTION.md) separately from an agent's analysis.
