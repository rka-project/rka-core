# Evidence loop: from an experiment to a bounded claim

This is the path the preview evidence operations are built for. It is exercised
end to end, on the operations' own published examples, by
`tests/test_mcp/test_evidence_loop_e2e.py`.

These operations are **preview**: they are callable and tested, but they do not
carry the v1 stability promise and are omitted from `rka_describe("")` unless
`include_preview=True` is passed. See [`PUBLIC_CONTRACT.md`](PUBLIC_CONTRACT.md).

## The loop

| Step | Operation | What it records |
|---|---|---|
| 1 | `create_experiment` | A plan (objective, protocol). Not a result. |
| 2 | `append_experiment_plan` | A new immutable plan version. Earlier versions stay addressable. |
| 3 | `transition_experiment` | Lifecycle status (`planned` -> `active` -> ...). |
| 4 | `create_experiment_run` | One execution, pinned to a `plan_version`. |
| 5 | `transition_experiment_run` | `start`, then `succeed` / `fail` / `cancel`. |
| 6 | `record_experiment_observation` | An append-only observation with its direction, including `negative` and `inconclusive`. |
| 7 | `add_evidence_locator` | Where exactly the value is: artifact or repository, content hash, pointer. |
| 8 | `create_interpretation_candidate` | A staged statement. Never a canonical claim. |
| 9 | `triage_interpretation_candidate` | Review, then promote or classify. |
| 10 | `set_claim_scope` | The reviewed boundary of a claim. |

Reads: `experiments`, `experiment_runs`, `experiment_observations`,
`interpretation_candidates`, `claim_scope`.

## Three things that are easy to get wrong

**An observation does not become a claim.** Only a candidate whose source is a
journal entry can be promoted (`action="promote"`, `grounding_verified=true`).
A candidate whose source is an `experiment_observation` is attached to an
existing claim instead:

```json
{"operation": "triage_interpretation_candidate", "id": "icd_...",
 "action": "classify_evidence", "target_entity_id": "clm_...",
 "evidence_role": "qualifier", "expected_revision": 3,
 "actor": "brain", "reason": "Inconclusive run qualifies the reported value."}
```

`evidence_role` is `support`, `qualifier`, `counterevidence` or `context`. So a
typical sequence is: write the finding as a note, stage and promote a candidate
from that note to get the claim, then attach each observation to it with the
role it actually plays.

**Read the scope revision before writing it.** `set_claim_scope` takes
`expected_revision`. It is `0` only for a claim that has no scope at all. A
claim promoted from a candidate already has revision `1`, an incomplete draft.
Read `current_revision` from `claim_scope` and pass that.

**Every guarded write returns the next revision.** Experiments, runs and
candidates are revision-guarded. Use the `revision` from the previous response;
a stale value is a `409`, not an overwrite.

## What the records do not say

- A succeeded run means execution completed, not that a claim is supported.
- A promoted claim has verified grounding and `evidence_status=unassessed`.
- A `ready` scope says the boundary is complete. It still carries the finding
  `CLAIM_EVIDENCE_UNASSESSED`.

Scientific support is a separate, explicit assessment (`review_claims` with
`evidence_status`).
