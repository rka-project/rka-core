import assert from "node:assert/strict"
import test from "node:test"
import { loadTypescript } from "./load-typescript.mjs"

const { resolveExpanded, toggledChoice } = await loadTypescript(
  new URL("../src/lib/expansion.ts", import.meta.url),
)
const { initialClusterDraft, hasClusterDraftChanges, clusterUpdatePayload, normalizeText } =
  await loadTypescript(new URL("../src/lib/clusterDraft.ts", import.meta.url))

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

test("a draft is compared with the cluster as it is now, not as it was opened", () => {
  // A background refetch can bring a newer saved value while an edit is open.
  // The draft is kept, and it reads as changed against the newer value.
  const draft = initialClusterDraft({ confidence: "moderate", synthesis: "Mine, unsaved." })
  const refetched = { confidence: "moderate", synthesis: "Theirs, saved elsewhere." }
  assert.equal(draft.synthesis, "Mine, unsaved.")
  assert.equal(hasClusterDraftChanges(draft, refetched), true)
})

test("saving trims the synthesis and stores an emptied one as null", () => {
  assert.deepEqual(clusterUpdatePayload({ confidence: "strong", synthesis: "  Holds. " }), {
    confidence: "strong", synthesis: "Holds.", synthesized_by: "brain",
  })
  assert.equal(clusterUpdatePayload({ confidence: "strong", synthesis: "   " }).synthesis, null)
  assert.equal(normalizeText(undefined), "")
})
