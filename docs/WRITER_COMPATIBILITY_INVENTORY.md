# Frozen Writer code in Core: inventory

Manuscript, planning and semantic-patch behaviour belongs to
[`rka-project/rka-writer`](https://github.com/rka-project/rka-writer). What
remains in Core is frozen: it changes only for correctness, security,
migration or compatibility. This page lists it so that a removal decision can
be made against a known scope. **No removal is scheduled.**
`removal_version` on these operations stays `not_scheduled`.

Counts were taken on `main` at Core 3.0.1 and will drift.

## What is here

| Layer | Contents | Size |
|---|---|---|
| MCP operations | 19 manuscript, 16 planning, 7 semantic-patch, 1 literature | 43 operations, disposition `writer-compatibility` |
| REST | Routes under the four prefixes in `WRITER_REST_PATH_PREFIXES` (`rka/contracts.py`) | 53 operations, marked deprecated in OpenAPI |
| Services | `manuscript_native.py`, `planning.py`, `manuscript_source.py`, `semantic_patch.py`, `legacy_writer_export.py`, `manuscript.py` | about 10,200 lines |
| Routes and models | `api/routes/manuscripts.py`, `planning.py`, `semantic_patches.py`, `manuscript_sources.py` and their models | about 2,900 lines |
| MCP handlers | In `rka/mcp/handlers/manuscript.py`, `manuscript_planning.py` and `semantic_patches.py` (in `rka/mcp/server.py` before #182) | 39 handlers, about 580 lines |
| Tables | 23 `manuscript*` tables and 4 `semantic_patch*` tables, created across 15 migrations | 27 tables |
| Dashboard | Manuscript Workbench page, three panels, five hooks | about 1,800 lines |
| Tests | Test files that mention these modules. Tests carrying the `writer` marker are deselected from the Core gate. | 55 files |

## How it is reached today

- MCP: only with `RKA_COMPAT_OPERATIONS=1`. The default profile does not
  advertise or accept these operations (see `rka/mcp/dispatch_profile.py`).
- REST: always. Responses carry `X-RKA-Compatibility-Status: deprecated`.
- A result of a deprecated MCP operation carries a `notices` entry when it is
  a JSON object or prose.

## What a removal has to settle first

1. **The data.** The 27 tables hold user records. Code can be deleted; rows
   cannot be recreated. The export in
   [`LEGACY_WRITER_EXPORT.md`](LEGACY_WRITER_EXPORT.md) is one-way and
   read-only, and has to be run on real projects before any table is dropped.
2. **The migrations.** Fifteen migrations create or alter these tables. A
   database upgraded from an older Core must still migrate cleanly, so the
   migrations stay even after the code goes; a later migration would drop the
   tables.
3. **Knowledge packs.** Packs export and import these tables. A pack written
   by a Core that has them must still import, or fail with a clear message.
4. **An owner per module.** Each module in the table above needs either an
   issue in `rka-writer` that replaces it, or a Core version that removes it.

## Not part of this inventory

- The typed dispatch, its handlers for Core operations, and the Core gate.
- The shelved Agentic operations (5 MCP, 10 REST), covered by
  [ADR 0013](adr/0013-shelve-agentic-and-focus-core-writer.md).
- The legacy MCP tool surface, removed in 3.1 by
  [ADR 0019](adr/0019-retire-the-legacy-mcp-tool-surface-in-3.1.md).
