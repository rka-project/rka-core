# Currentness and reviewed staleness

Core derives currentness from stored signals with one policy. Attribution is
declared provenance, not authentication. A review is not scientific validation.

| Signal | Currentness | Review queue |
| --- | --- | --- |
| No invalidation, green | Current | Closed |
| Yellow warning only | Current with warning | Open |
| Red warning | Not current | Open |
| Structural `stale` / `needs_reprocessing` | Not current | Open unless reviewed |
| Superseded/retracted/inactive lifecycle or expired validity | Not current | Independent of review |
| Reviewed current/dismissed | Current only if no other invalidation | Closed until new signal or aging interval |
| Reviewed historical/retired/superseded/retracted | Not current | Closed until a new signal |

`resolve_stale` records a nonblank rationale, declared actor and optional
same-project journal, closes the freshness flag and returns an audit receipt.
It never clears structural invalidation or changes source lifecycle. Exact
retries reuse the receipt; a different resolution requires reflagging. New
direct or propagated flags clear active review fields but preserve audit history.
Raw `stale=false` updates are rejected; re-distillation is separate from review.

## Handover and automatic context

Default overview and topic context use active journal entries. Superseded
or retracted confidence, a historical status or a replacement link excludes
the entry from this automatic selection, including the pinned tier. A draft
can still be inspected explicitly and carries a draft label. Historical
anchors carry a historical label. Search ranks drafts behind current records
and identifies draft status. An explicit journal list filter for a
historical status or confidence can retrieve the corresponding entries.

An active replacement in the same project clears the old pin and marks
dependent claims and clusters for review in the same transaction. An
inactive replacement or a second successor to the same entry returns a
conflict. A retry of a successful creation using the same request ID and
payload still returns the original creation receipt. Read the current
entry separately to discover subsequent changes.

The additional handover review in freshness checks and
`GET /api/maintenance/summary?include_handover=true` compares the newest
active log, directive or decision with older project status and active
pins in the same project. Timestamps can reflect unrelated edits. The
comparison prompts a reader to inspect the disagreement, if any. It never
expires a directive, rewrites the summary or changes the freshness counts.
Missing or equal timestamps cannot establish agreement.

Omit blockers to preserve the list on a partial project update. An explicit
empty list clears it. Checkpoints accept `all` as a filter across states.
The review queue uses `reviewed` for acknowledged, resolved and dismissed
items together. Narrow it by target_type or flag, or request a single state.

REST: `POST /api/freshness/resolve-stale`. MCP: typed `resolve_stale` and the
deferred adapter. Resolution fields are portable research data; hashes do not
authenticate the actor. No production records are modified by this change.
