# Evidence loop: from an experiment to a bounded claim

This is the path the preview evidence operations are built for. It is exercised
end to end, on the operations' own published examples (see
`rka_describe("<operation>")`), by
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
journal entry can be promoted (`action="promote"`, `grounding_verified=true`,
and the candidate must carry a `proposed_claim_type`). A candidate whose source
is an `experiment_observation` is staged with `locator_kind="record"` and
`locator_value="full_record"`, and is attached to an existing claim instead:

```json
{"operation": "triage_interpretation_candidate", "project_id": "prj_...",
 "id": "icd_...", "action": "classify_evidence",
 "target_entity_id": "clm_...", "evidence_role": "qualifier",
 "expected_revision": 2, "actor": "brain",
 "reason": "Inconclusive run qualifies the reported value."}
```

`expected_revision` is the candidate's current revision: 2 after create and
`start_review`, one more for each hint added in between.

`evidence_role` is `support`, `qualifier`, `counterevidence` or `context`. So a
typical sequence is: write the finding as a note, stage and promote a candidate
from that note to get the claim, then attach each observation to it with the
role it actually plays.

**Read the scope revision before writing it.** `set_claim_scope` takes
`expected_revision`. It is `0` only for a claim that has no scope at all. A
claim promoted from a candidate already has revision `1`, an incomplete draft.
Read `current_revision` from `claim_scope` and pass that.

**A run must be started before it can hold a result.** Recording an
observation on a run that is still `queued` is a `409`. Do step 5 (`start`)
first.

**Every guarded write returns the next revision.** Experiments, runs and
candidates are revision-guarded. Use the `revision` from the previous response;
a stale value is a `409`, not an overwrite.

## Checking someone else's work

An executor's run is one party's account. `record_execution_audit` lets a
second party state what it checked and concluded, for a mission, a run or an
observation:

```json
{"operation": "record_execution_audit", "project_id": "prj_...",
 "target_type": "experiment_run", "target_id": "run_...",
 "auditor_actor": "executor", "auditor_tool": "claude_code",
 "verdict": "verified_with_caveats",
 "checks": [{"dimension": "metric_correctness", "status": "pass"},
            {"dimension": "baseline_fairness", "status": "warn",
             "note": "Baseline used default hyperparameters."}],
 "summary": "Metric code is correct; the baseline was not tuned."}
```

- Audits are append-only. A later audit becomes the current state; earlier
  ones stay in `execution_audits`.
- `mission`, `experiment_runs` and `experiment_observations` reads carry the
  latest state in `audit`. Its `status` is `unverified` until someone checks.
- `independent` is `true` when `auditor_tool` differs from every executor
  recorded on the mission that produced the work, `false` when it matches one,
  and `null` when either is not recorded. Record `executor_target` on the
  mission, or `executor_meta` in the report, for this to be known. It is
  derived on every read, so a report submitted after an audit is taken into
  account. Tool names are free text and are compared loosely: case, spacing
  and punctuation are ignored, and one name containing the other counts as the
  same tool. A doubtful case reads as not independent.
- Audits travel in a knowledge pack with the project; the records they point
  at are re-keyed on import.
- An audit of a run says nothing about its mission or its observations. Each
  is audited on its own.

## Checking a statement against the record

Before a claim is repeated in a report, `claim_verification_pack` returns what
the record holds for it in one read:

```json
{"operation": "claim_verification_pack", "project_id": "prj_...",
 "claim_ids": ["clm_..."]}
```

Select with `claim_ids`, `cluster_ids`, `research_question_ids` or short
`angle_queries`; at least one is required. Each entry carries:

- `claim`: text, `evidence_status`, `verified`, staleness and `currentness`.
- `scope`: readiness, its findings, and the current contract (conditions,
  uncertainty, extension policy, prohibited extensions, falsifier).
- `evidence`: one item per active reviewed evidence relation, with its `role`
  (`support`, `qualifier`, `counterevidence`, `context`), the observation
  (direction, value, sample size), its locators, the run, the missions whose
  report named the run or observation, and the audit state of each. A mission
  that is only bound to the same experiment is not listed.
- `contradictions`: claims linked by a `contradicts` edge, with their text and
  whether each is still `current`. Resolving a contradiction keeps the edge and
  marks the rejected claim not current.
- `review_flags`: open review-queue items on the claim or its clusters.
- `warnings`: what is missing or open, each with a `code`.

| Code | Meaning |
|---|---|
| `claim_not_reviewed` | `evidence_status` is `unassessed` |
| `claim_evidence_contradicted`, `claim_evidence_inconclusive` | the recorded assessment is not supportive |
| `claim_not_current` | stale, retracted, superseded, retired or outside its validity window; `reasons` says which |
| `claim_currency_uncertain` | currency is in doubt (for example staleness `yellow`) |
| `scope_not_ready` | the scope contract is missing, incomplete or unreviewed |
| `no_reviewed_evidence` | no active evidence relation |
| `counterevidence_present` | a reviewed observation counts against the claim |
| `open_contradiction` | a contradicting claim that is still current is linked |
| `observation_without_locator` | the value cannot be traced to exact bytes |
| `run_not_succeeded` | the run is not in `succeeded` |
| `run_not_audited`, `mission_not_audited` | no execution audit recorded |
| `run_audit_<status>`, `mission_audit_<status>`, `observation_audit_<status>` | the latest audit is `disputed` or `failed` |
| `run_audit_not_independent`, `mission_audit_not_independent`, `observation_audit_not_independent` | the passing audit was made with the tool that did the work |

The pack reports what is recorded. An empty `warnings` list means none of the
checks above fired; it does not mean the claim is true. The pack writes
nothing and produces no prose.

## What the records do not say

- A succeeded run means execution completed, not that a claim is supported.
- A promoted claim has verified grounding and `evidence_status=unassessed`.
- A `ready` scope says the boundary is complete. It still carries the finding
  `CLAIM_EVIDENCE_UNASSESSED`.

Scientific support is a separate, explicit assessment (`review_claims` with
`evidence_status`).
