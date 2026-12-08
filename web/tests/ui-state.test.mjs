import assert from "node:assert/strict"
import test from "node:test"
import { loadTypescript } from "./load-typescript.mjs"

const { resolveExpanded, toggledChoice } = await loadTypescript(
  new URL("../src/lib/expansion.ts", import.meta.url),
)
const {
  initialClusterDraft, hasClusterDraftChanges, clusterUpdatePayload, normalizeText,
  currentClusterDraft, editClusterDraft, savedReviewChangedSinceEdit,
} = await loadTypescript(new URL("../src/lib/clusterDraft.ts", import.meta.url))

test("an untouched journal card follows the focus, in both directions", () => {
  assert.equal(resolveExpanded(null, true), true)
  // It used to stay open after the focus moved on.
  assert.equal(resolveExpanded(null, false), false)
})

test("once the user toggles a card, their choice outlives the focus", () => {
  const collapsedByUser = toggledChoice(resolveExpanded(null, true))
  assert.equal(collapsedByUser, false)
  assert.equal(resolveExpanded(collapsedByUser, true), false)
  const openedByUser = toggledChoice(resolveExpanded(null, false))
  assert.equal(resolveExpanded(openedByUser, false), true)
  assert.equal(resolveExpanded(openedByUser, true), true)
})

test("a cluster opens with its saved review as the draft", () => {
  assert.deepEqual(
    initialClusterDraft({ confidence: "moderate", synthesis: "Latency holds." }),
    { confidence: "moderate", synthesis: "Latency holds." },
  )
  assert.deepEqual(
    initialClusterDraft({ confidence: "emerging", synthesis: null }),
    { confidence: "emerging", synthesis: "" },
  )
})

test("only a real edit counts as a change; surrounding whitespace does not", () => {
  const cluster = { confidence: "moderate", synthesis: "Latency holds." }
  const draft = initialClusterDraft(cluster)
  assert.equal(hasClusterDraftChanges(draft, cluster), false)
  assert.equal(hasClusterDraftChanges({ ...draft, synthesis: "  Latency holds.\n" }, cluster), false)
  assert.equal(hasClusterDraftChanges({ ...draft, synthesis: "Latency regressed." }, cluster), true)
  assert.equal(hasClusterDraftChanges({ ...draft, confidence: "strong" }, cluster), true)
  assert.equal(hasClusterDraftChanges({ confidence: "emerging", synthesis: "" },
    { confidence: "emerging", synthesis: null }), false)
})

test("an untouched form follows the cluster as loaded, including a newer review", () => {
  // The detail can be served from a stale cache first and refreshed after.
  const stale = { confidence: "moderate", synthesis: "Old cached review." }
  const fresh = { confidence: "strong", synthesis: "Review saved elsewhere." }
  assert.deepEqual(currentClusterDraft(null, stale), initialClusterDraft(stale))
  assert.deepEqual(currentClusterDraft(null, fresh), initialClusterDraft(fresh))
  assert.equal(savedReviewChangedSinceEdit(null, fresh), false)
})

test("an edit is kept across a refetch, and the reviewer is told the saved review moved", () => {
  const opened = { confidence: "moderate", synthesis: "Opened with this." }
  let edit = editClusterDraft(null, opened, { synthesis: "Mine, unsaved." })
  edit = editClusterDraft(edit, opened, { confidence: "strong" })
  assert.deepEqual(edit.draft, { confidence: "strong", synthesis: "Mine, unsaved." })
  assert.deepEqual(edit.base, initialClusterDraft(opened))
  assert.equal(savedReviewChangedSinceEdit(edit, opened), false)

  const refetched = { confidence: "moderate", synthesis: "Theirs, saved elsewhere." }
  assert.deepEqual(currentClusterDraft(edit, refetched), edit.draft)
  assert.equal(hasClusterDraftChanges(currentClusterDraft(edit, refetched), refetched), true)
  assert.equal(savedReviewChangedSinceEdit(edit, refetched), true)
  // A later keystroke keeps the original base, so the warning stays.
  const later = editClusterDraft(edit, refetched, { synthesis: "Mine, still unsaved." })
  assert.equal(savedReviewChangedSinceEdit(later, refetched), true)
})

test("saving trims the synthesis and stores an emptied one as null", () => {
  assert.deepEqual(clusterUpdatePayload({ confidence: "strong", synthesis: "  Holds. " }), {
    confidence: "strong", synthesis: "Holds.", synthesized_by: "brain",
  })
  assert.equal(clusterUpdatePayload({ confidence: "strong", synthesis: "   " }).synthesis, null)
  assert.equal(normalizeText(undefined), "")
})
