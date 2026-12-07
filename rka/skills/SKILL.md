# RKA Skills

RKA packages capability in MCP tools and operating expertise in role-specific skills.
Use exactly one role skill for the current session:

- `brain/SKILL.md` for strategy, literature review, research-map review, and decisions
- `executor/SKILL.md` for implementation, experiments, mission work, and reports
- `pi/SKILL.md` for supervision, checkpoint resolution, and preserving PI intent

Manuscript drafting is intentionally not an RKA Core role. Install and invoke
the independent `rka-writer` plugin when writing support is wanted. Core keeps
research records and provenance available through its public MCP contract.

## Common Rules

- **Pin the project for the whole conversation, every session.** v2.6+: every project-scoped operation requires `project_id` as a typed field on `args`. There is no longer a per-process active project on the MCP server, and the `RKA_PROJECT` env var was removed. State the project at the start (e.g. "we're working on prj_01KSMW9R…"); call `rka_query(args={"operation": "list_projects"})` once to discover the canonical ID if you don't know it; then thread `"project_id": "prj_..."` on every subsequent `rka_query` / `rka_execute` call. The legacy `rka_set_project` is a deprecated no-op.
- **v2.7.0+ tool surface.** The always-on tools at the MCP server are `rka_query(args)` for reads, `rka_execute(args)` for writes, `rka_describe(operation)` for schema lookup, `rka_load_tools` / `rka_help` as escape hatches into the legacy tools, and `rka_list_skills` / `rka_read_skill` for the packaged guides. Call `rka_describe("")` for the live operation index and counts. The typed Pydantic models behind `rka_query` / `rka_execute` render as `inputSchema.oneOf` with per-branch enum + required-field enforcement, so wrong enum values and missing provenance are rejected at the schema layer BEFORE the call dispatches.
- Treat journal, decisions, literature, and missions as canonical records.
- Treat claims, evidence clusters, and review items as derived knowledge that must stay linked to sources.
- Never create orphaned entities. Always provide `related_journal`, `related_decisions`, `related_mission`, or `motivated_by_decision` when applicable.
- Preserve PI attribution exactly: when recording PI guidance, use `source="pi"` and `verbatim_input` with the PI's exact words.
- Use the Research Map and review queue for interpretation work; do not let generated summaries become the canonical truth.

## Fallback

If the MCP instruction block and these skill files disagree, follow these skill files.
