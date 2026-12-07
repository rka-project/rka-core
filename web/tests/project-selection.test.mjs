import assert from "node:assert/strict"
import test from "node:test"
import { loadTypescript } from "./load-typescript.mjs"

const { applyProjectChoice, readConfirmedProject, saveProjectChoice, CONFIRMED_PROJECT_SELECTION_KEY, PROJECT_SELECTION_STORAGE_KEY } =
  await loadTypescript(new URL("../src/lib/projectSelection.ts", import.meta.url))

function storage(seed = {}) {
  const data = new Map(Object.entries(seed))
  return { data, getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value), removeItem: (key) => data.delete(key) }
}

function choiceActions(publishedId, candidateId = publishedId) {
  const calls = []
  return { calls, publishedId, candidateId,
    revokeScope: () => calls.push(["revoke"]),
    persistChoice: (id) => calls.push(["persist", id]),
    setCandidate: (id) => calls.push(["candidate", id]),
  }
}

test("reselecting the published project never revokes scope or remounts pages", () => {
  for (const id of ["prj_one", "proj_default"]) {
    const actions = choiceActions(id)
    applyProjectChoice(" " + id + " ", actions)
    assert.deepEqual(actions.calls, [["persist", id]])
  }
})

test("switching revokes before publishing state, while clearing always cancels pending choice", () => {
  const switched = choiceActions("prj_one")
  applyProjectChoice("prj_two", switched)
  assert.deepEqual(switched.calls, [["revoke"], ["persist", "prj_two"], ["candidate", "prj_two"]])
  const pending = choiceActions(null)
  applyProjectChoice(null, pending)
  assert.deepEqual(pending.calls, [["revoke"], ["persist", null], ["candidate", null]])
})

test("a published id does not suppress a different pending candidate", () => {
  const actions = choiceActions("prj_one", "prj_two")
  applyProjectChoice("prj_one", actions)
  assert.deepEqual(actions.calls, [["revoke"], ["persist", "prj_one"], ["candidate", "prj_one"]])
})

test("a fresh browser has no project and reading does not persist a fallback", () => {
  const saved = storage()
  assert.equal(readConfirmedProject(saved), null)
  assert.equal(saved.data.size, 0)
})

test("legacy automatic and non-default selections both require one confirmation", () => {
  for (const id of ["proj_default", "prj_old"]) {
    const saved = storage({ [PROJECT_SELECTION_STORAGE_KEY]: id })
    assert.equal(readConfirmedProject(saved), null)
    assert.equal(saved.getItem(PROJECT_SELECTION_STORAGE_KEY), id)
  }
})

test("an explicitly selected Default Project remains valid on reload", () => {
  const saved = storage()
  saveProjectChoice("proj_default", saved)
  assert.equal(readConfirmedProject(saved), "proj_default")
})

test("selection trims ids; clearing never falls back to default", () => {
  const saved = storage()
  saveProjectChoice(" prj_selected ", saved)
  assert.equal(readConfirmedProject(saved), "prj_selected")
  saveProjectChoice(null, saved)
  assert.equal(readConfirmedProject(saved), null)
  assert.equal(saved.getItem(PROJECT_SELECTION_STORAGE_KEY), null)
})

test("malformed or unsupported stored choices fail closed", () => {
  for (const raw of ["invalid", "null", "[]", '{"version":2,"projectId":"prj_x"}',
    '{"version":1,"projectId":4}', '{"version":1,"projectId":"  "}']) {
    assert.equal(readConfirmedProject(storage({ [CONFIRMED_PROJECT_SELECTION_KEY]: raw })), null)
  }
})

test("unavailable browser storage does not break current-tab interaction", () => {
  const blocked = { getItem() { throw Error("blocked") }, setItem() { throw Error("blocked") },
    removeItem() { throw Error("blocked") } }
  assert.equal(readConfirmedProject(blocked), null)
  assert.doesNotThrow(() => saveProjectChoice("prj_x", blocked))
  assert.doesNotThrow(() => saveProjectChoice(null, blocked))
})

const { projectListState } = await loadTypescript(new URL("../src/lib/projectSelection.ts", import.meta.url))
const list = (overrides = {}) => ({
  projectIds: ["prj_one", "prj_two"], isError: false, isSuccess: true, isFetching: false, ...overrides,
})

test("a failed background refresh keeps the confirmed project and never blocks", () => {
  // TanStack Query keeps the last good list while reporting the refetch error.
  const state = projectListState("prj_one", list({ isError: true, isSuccess: false }))
  assert.deepEqual(state, {
    selectedExists: true, selectionChecked: false, listUnavailable: false, refreshFailed: true,
  })
})

test("an error with no list at all blocks, because nothing can be validated", () => {
  const state = projectListState("prj_one", list({ projectIds: undefined, isError: true, isSuccess: false }))
  assert.equal(state.listUnavailable, true)
  assert.equal(state.selectedExists, false)
  assert.equal(state.refreshFailed, false)
})

test("only a settled successful list can establish that a project is gone", () => {
  assert.deepEqual(projectListState("prj_gone", list()), {
    selectedExists: false, selectionChecked: true, listUnavailable: false, refreshFailed: false,
  })
  // Still refreshing, or refreshed with an error: absence is not established.
  assert.equal(projectListState("prj_gone", list({ isFetching: true })).selectionChecked, false)
  assert.equal(projectListState("prj_gone", list({ isError: true, isSuccess: false })).selectionChecked, false)
})

test("no candidate never counts as an existing selection", () => {
  assert.equal(projectListState(null, list()).selectedExists, false)
})
