import assert from "node:assert/strict"
import test from "node:test"
import { loadTypescript } from "./load-typescript.mjs"

const { api, setApiProjectId } = await loadTypescript(new URL("../src/api/client.ts", import.meta.url))

function record(t, body = "[]", status = 200) {
  const calls = []
  t.mock.method(globalThis, "fetch", async (url, options = {}) => {
    calls.push({ url, method: options.method ?? "GET", body: options.body })
    return new Response(status === 204 ? null : body, { status })
  })
  return calls
}

test("journal reads send only the filters that were given", async (t) => {
  setApiProjectId("prj_synthetic")
  const calls = record(t)
  await api.listNotes()
  await api.listNotes({ phase: "analysis", limit: 5 })
  await api.listNotes({ phase: "", type: "finding", limit: 0 })
  assert.deepEqual(calls.map((call) => call.url), [
    "/api/notes",
    "/api/notes?phase=analysis&limit=5",
    "/api/notes?type=finding",
  ])
  assert.ok(calls.every((call) => call.method === "GET" && call.body === undefined))
})

test("a journal write posts its payload as JSON to the collection", async (t) => {
  setApiProjectId("prj_synthetic")
  const calls = record(t, JSON.stringify({ id: "jrn_1" }))
  const created = await api.createNote({ content: "A note", type: "note" })
  assert.equal(created.id, "jrn_1")
  assert.equal(calls[0].url, "/api/notes")
  assert.equal(calls[0].method, "POST")
  assert.deepEqual(JSON.parse(calls[0].body), { content: "A note", type: "note" })
})

test("mission reads filter by status and address one mission by id", async (t) => {
  setApiProjectId("prj_synthetic")
  const calls = record(t)
  await api.listMissions()
  await api.listMissions({ status: "active" })
  await api.getMission("mis_1")
  assert.deepEqual(calls.map((call) => call.url), [
    "/api/missions", "/api/missions?status=active", "/api/missions/mis_1",
  ])
})

test("the research map addresses the map, a question, a cluster and its claims", async (t) => {
  setApiProjectId("prj_synthetic")
  const calls = record(t)
  await api.getResearchMap()
  await api.getRQClusters("dec_1")
  await api.getClusterDetail("ecl_1")
  await api.getClusterClaims("ecl_1")
  assert.deepEqual(calls.map((call) => call.url), [
    "/api/research-map",
    "/api/research-map/rq/dec_1",
    "/api/research-map/cluster/ecl_1",
    "/api/research-map/cluster/ecl_1/claims",
  ])
})

test("a cluster edit is a PUT to the cluster, carrying only the edited fields", async (t) => {
  setApiProjectId("prj_synthetic")
  const calls = record(t, JSON.stringify({ id: "ecl_1" }))
  await api.updateCluster("ecl_1", { confidence: "strong", synthesis: null })
  assert.equal(calls[0].url, "/api/clusters/ecl_1")
  assert.equal(calls[0].method, "PUT")
  assert.deepEqual(JSON.parse(calls[0].body), { confidence: "strong", synthesis: null })
})

test("every scoped request carries the selected project", async (t) => {
  setApiProjectId("prj_synthetic")
  const headers = []
  t.mock.method(globalThis, "fetch", async (_url, options = {}) => {
    headers.push(options.headers.get("X-RKA-Project"))
    return new Response("[]", { status: 200 })
  })
  await api.listNotes()
  await api.listMissions()
  await api.getResearchMap()
  assert.deepEqual(headers, ["prj_synthetic", "prj_synthetic", "prj_synthetic"])
  setApiProjectId(null)
})
