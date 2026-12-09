# CLAUDE.md — RKA Codebase (Executor instructions)

This is the **Research Knowledge Agent (RKA)** source repository.
When working here you are modifying the tool itself, not using it for research.

---

## Stack

| Layer | Technology |
|---|---|
| MCP server | `rka/mcp/server.py` — MCP SDK 2.x `MCPServer` (formerly FastMCP), stdio, thin HTTP proxy to REST; startup tools and the stable import path. Shared runtime (`mcp` instance, `tool()`, `_TOOL_REGISTRY`, `_client`, helpers) in `rka/mcp/core.py`; internal handlers in `rka/mcp/handlers/` (one module per domain); prompts in `rka/mcp/prompts.py` |
| REST API | `rka/api/` — FastAPI, mounted under `/api/` |
| Services | `rka/services/` — all business logic, shared by MCP + REST |
| DB | SQLite + FTS5 + sqlite-vec, schema in `rka/db/schema.sql` |
| Web UI | `web/` — React + Vite + shadcn/ui, built to `web/dist/` (served by FastAPI) |
| CLI | `rka/cli.py` — `rka serve` (REST+UI), `rka mcp` (MCP stdio) |

## Key Conventions

- **Actor values**: `brain | executor | pi | llm | web_ui | system` — enforced by DB CHECK constraint
- **ID prefix**: `jrn_` journal, `lit_` literature, `dec_` decision, `mis_` mission, `clm_` claim, `ecl_` evidence cluster, `chk_` checkpoint, `prj_` project, `lnk_` entity link, `scn_` scan
- **MCP tools and handlers**: functions decorated with `@tool(...)` (`rka/mcp/core.py`) are recorded in `_TOOL_REGISTRY`. The startup tools are in `server.py`; the internal handlers are in `rka/mcp/handlers/*.py`, imported by `rka/mcp/handlers/__init__.py` in registry order. Handler modules import from `rka.mcp.core`, never from `rka.mcp.server`, which re-exports every name the single-file module had; only those with `startup=True` (the five startup tools, plus `rka_start_session` with `RKA_SKILL_TOOLS=1`) are MCP tools. Every other `rka_*` function is an internal handler that a typed `rka_query` / `rka_execute` operation reaches; `tests/test_mcp/test_handler_reachability.py` fails on a handler no operation reaches. Do not tell callers to use a handler name; use `rka_execute(operation='...')`.
- **MCP prompts**: defined in `rka/mcp/prompts.py` via `@mcp.prompt()`, registered when `server.py` imports it
- **Patching MCP helpers in tests**: a shared helper such as `_client` is bound separately in `core.py`, `server.py` and each handler module; patch it with `tests/test_mcp/shared_patch.py::patch_shared`, not `monkeypatch.setattr(server, ...)`, which no longer reaches the handlers
- **API routes**: thin adapters only — no business logic, always delegate to service layer
- **Tests**: Core is `python -m pytest --strict-markers -m "not writer and not agentic" -n auto` (pytest-xdist, one worker per core; CI uses `-n 4`). Without `-n` it runs serially: do that to debug one test (`pytest path::test_name`, `--pdb`). Tests must be order-independent; no test is marked serial. See [`docs/CORE_PROFILE.md`](docs/CORE_PROFILE.md)
- **MCP tool surface**: 3 dispatch tools (`rka_query` / `rka_execute` / `rka_describe`) + 2 package-only skill reads (`rka_list_skills` / `rka_read_skill`) = 5 startup tools, and nothing else is loadable. Skill reads do not contact the backend or fire project hooks; their read-only annotations do not grant permissions. Typed operation schemas retain per-branch enums and required fields. Use `rka_describe("")` for the live operation index. The handlers behind the dispatch are internal functions registered in `_TOOL_REGISTRY` by the `@tool()` decorator in `rka/mcp/core.py` and live in `rka/mcp/handlers/` (`startup=True` publishes one on tools/list; the startup tools are in `server.py`). `rka_load_tools`, `rka_help`, the v2.7.0a2 verb tools and `RKA_LEGACY_TOOLS` were removed in 3.1 ([ADR 0019](docs/adr/0019-retire-the-legacy-mcp-tool-surface-in-3.1.md)). The default `rka_query` / `rka_execute` unions advertise Core-owned operations only; frozen Writer, shelved Agentic and Core-legacy branches need `RKA_COMPAT_OPERATIONS=1` (read at import, see `rka/mcp/dispatch_profile.py`). The startup schema has a byte budget enforced by `tests/test_mcp/test_dispatch_profile.py`. `RKA_SKILL_TOOLS=1` adds only the optional `rka_start_session` helper to the normal startup surface (6 tools); it is not needed to read skills and does not enable remote MCP. Core 3.0.0 disables HTTP/SSE MCP and old OAuth/tunnel entry points; see [`docs/REMOTE_ACCESS.md`](docs/REMOTE_ACCESS.md). Normal local clients leave both compatibility flags unset. The historical architecture is in [`docs/v2.6.x-v2.7.0-tool-surface-arc.md`](docs/v2.6.x-v2.7.0-tool-surface-arc.md).
- **Credential management**: use `rka cred` subcommands (`init` / `set` / `get` / `env` / `propagate` / `check`) — vault lives at `~/.config/rka/creds.env` (XDG-compliant, mode 0600). Never commit creds to any repo or `.env` tracked by git. Full reference: [`docs/CRED_VAULT.md`](docs/CRED_VAULT.md).

## Active product boundary

- RKA Core owns durable research records, provenance, integrity, retrieval,
  migrations, and public REST/MCP contracts.
- New manuscript, Writer, or Workbench behavior belongs in
  [`rka-project/rka-writer`](https://github.com/rka-project/rka-writer), not
  this repository. Legacy manuscript/Workbench surfaces in Core are frozen;
  change them only for correctness, security, migration, or compatibility.
- Agentic orchestration is shelved and unsupported. Do not add new Agentic
  runtime, packaging, installation, or feature work without a new explicit PI
  decision; see [ADR 0013](docs/adr/0013-shelve-agentic-and-focus-core-writer.md).
- Core must install, start, and test without either downstream product.

## Running and verification

```bash
# Start all services (API + web dashboard + background worker)
docker compose up -d

# View logs
docker compose logs -f rka

# Rebuild after code changes
docker compose up -d --build

# Run the Core test gate from a development environment, in parallel
# (pytest-xdist; drop `-n auto` to run serially, e.g. to debug one test)
python -m pytest -q --tb=short --strict-markers \
  -m "not writer and not agentic" -n auto

# Verify migrations, REST, MCP, worker, sqlite-vec, and built dashboard
python scripts/core_startup_smoke.py --require-web --require-vec

# Rebuild web UI after frontend changes (done automatically during docker build)
# For local iteration: cd web && npm run build, then rebuild container
```

## After Frontend Changes

The web UI is built during `docker build`. To apply frontend changes:
```bash
docker compose up -d --build
```

## MCP Configuration

The MCP binary is installed via `uv tool` (outside the Docker container) because
Claude Desktop/Code needs a local stdio process. It proxies all calls to the
Docker container's REST API.

```bash
# Install / re-install after code changes:
uv tool install --force --reinstall .   # from repo root, all platforms
# Binary: ~/.local/bin/rka (macOS/Linux) or %USERPROFILE%\.local\bin\rka.exe (Windows)
```

`~/Library/Application Support/Claude/claude_desktop_config.json`:
```json
"rka": { "command": "/Users/<user>/.local/bin/rka", "args": ["mcp"] }
```

After code changes to `rka/mcp/` (`server.py`, `core.py`, `handlers/`, `prompts.py`) or other source files:
1. `uv tool install --force --reinstall .` — update the MCP binary
2. `docker compose up -d --build` — update the API server + worker

## Common Pitfalls

- `actor="import"` is not a valid actor — use `actor="system"` for programmatic ingestion
- The MCP server is stateless; it proxies all calls to the REST API at `RKA_API_URL` (default: `http://127.0.0.1:9712`)
- `web/` previously had a nested `.git` — do not re-introduce submodule state there
- Large files (>10 MB) use fast composite hashing; text files are capped at 200K chars in scan
- The database lives in the Docker volume `rka-data` at `/data/rka.db` — do not use a local `rka.db`
- Keep multi-container Docker deployments on a shared **named volume**. Phase-2 sqlite-vec startup serializes server/worker with the cross-platform advisory lock `<db>.phase2.lock`; Docker Desktop host bind mounts do not reliably propagate filesystem locks across containers. If a custom deployment cannot colocate the lock with the DB on a lock-capable shared filesystem, set `RKA_PHASE2_LOCK_PATH` to one that is shared by every RKA process.
- Database clients now also retain a lifetime slot under `<db>.runtime-locks`. Offline embedding maintenance owns the admission gate and requires all API/worker/CLI and old/uncooperative peers stopped. Never delete lock files or unfinished recovery markers to bypass contention. Use `rka admin embedding rebuild/resume/rollback` with explicit paths; see [the operator workflow](docs/embedding-inspection.md). Phase-2 lock overrides do not relocate lifetime locks. Native FastEmbed runs in a spawned child with effective 2 KiB input / 4 KiB batch-padding ceilings. HTTP backends default to 16 KiB prepared inputs, retaining 16 KiB batch/padding ceilings and explicit tighter saved limits; see [resource limits](docs/embedding_backends.md#resource-limits-unreleased-hardening).
- There is no local `.venv` — all server/worker processes run in Docker
- `docker compose restart` does **not** reload service code — always use `docker compose up -d --build` for any change under `rka/`. Restart only suffices for migration-only changes (the migration runner queries `schema_migrations` on startup).
- **Auto-mode push-to-main is gated**: when an Executor session runs in auto-mode (no per-tool-call confirmation), direct `git push origin main` is blocked by a safety classifier and requires explicit PI authorization in the transcript (a sentence like *"push to main"* or *"go ahead and push to main"*) to unblock. For any main-branch mission spec, the T5/release task should anticipate this and PI should plan to ratify the push step explicitly. The block is one-shot per push — after PI authorizes, the push proceeds and subsequent operations resume normal flow. Surfaced empirically during D4 mission (v2.5.4) per `dec_01KS0BVPCYK4CBG5TKKG1QK4HM` close-out.
- **Startup discovery**: five tools are advertised on connect, including the two packaged skill reads, and the list never changes during a session. Call `rka_read_skill` directly. Query `rka_describe("")` for the live operation inventory.

## Embedding backend configuration (v2.4.0+)

Pluggable embedding backends (FastEmbed, OpenAI-compat HTTP, Ollama) configurable
in the web UI at **Settings → Embeddings**. Persistent config at
`/data/embedding_config.json` (file-mode 0600, owner-readable only because of the
optional `api_key`). Full reference: [`docs/embedding_backends.md`](docs/embedding_backends.md).

LLM-driven features (`rka_ask`, `rka_generate_summary`, web-UI Q&A page) were
removed in v2.4.0 per `jrn_01KRNZBS50K250HHHHEC58E4GC`. RKA Core does not run
server-side synthesis; connected clients may synthesize from retrieved records.
`/api/capabilities` no longer returns the `llm` field (BREAKING-IN-MINOR;
documented in `CHANGELOG.md`).

## macOS AppleDouble Quirks (external / network / sync volumes)

On macOS, certain volumes — external drives, SMB/AFP network mounts, OneDrive / Dropbox / iCloud sync folders, and some case-insensitive filesystems — don't fully support extended attributes. macOS works around this by creating `._*` AppleDouble companion files alongside every file Python tools write (in `build/`, `rka.egg-info/`, project root). These break both `docker compose build` (fails with "failed to xattr ... operation not permitted") and `uv tool install` (fails with "No such file or directory: '._requires.txt'") even with `COPYFILE_DISABLE=1` set. If you cloned the repo into `~/Documents` on a stock APFS volume you'll never see this; if you cloned it onto an external drive or a synced folder, you will.

**Before any rebuild**, purge resource-fork files:

```bash
find . -maxdepth 2 -name '._*' -not -path './.git/*' -delete
```

**If `uv tool install --force --reinstall .` still fails on `._requires.txt`** (the build process re-creates AppleDouble files in `build/` on the fly), install from a `/tmp` clone instead — `/tmp` is on a stock APFS volume that doesn't have the xattr quirk:

```bash
rm -rf /tmp/rka-build && git clone -q --depth 1 "$PWD" /tmp/rka-build
cd /tmp/rka-build && UV_CACHE_DIR=/tmp/uv-cache uv tool install --force --reinstall .
```

**If `docker compose build` succeeds but the new image isn't picked up**, force-recreate:

```bash
docker compose up -d --force-recreate
```

(Plain `docker compose up -d --build` can hit the build cache or skip recreation if Compose decides nothing changed; `--force-recreate` is the reliable post-rebuild path.)
