"""Workspace scan and bootstrap handlers.

Internal handlers reached through the typed ``rka_query`` / ``rka_execute``
dispatch; moved verbatim out of ``rka/mcp/server.py`` (#182).
``rka.mcp.server`` re-exports every name defined here.
"""

from __future__ import annotations

from pathlib import (
    Path,
)
from rka.mcp.core import (
    _client,
    _raise_with_detail,
    tool,
)


# ============================================================
# Workspace Bootstrap
# ============================================================


@tool(category="workspace")
async def rka_scan_workspace_tree(
    folder_path: str,
    max_depth: int = 2,
    *,
    project_id: str,
) -> str:
    """Show the directory tree of a workspace folder with file counts and sizes.

    This is the FIRST tool to call when exploring a new workspace. It
    returns a fast, shallow overview without reading file contents or
    computing hashes. Use the output to decide which subdirectories to
    scan in detail with rka_scan_workspace.

    Requires RKA_HOST_FILE_ROOTS in the MCP process environment. Only
    operator-authorized local directories are read; links and reparse
    points are skipped. Entry, file, depth and elapsed-time budgets make
    the result a bounded overview, not a complete filesystem inventory.

    Typical workflow:
      1. rka_scan_workspace_tree(folder_path)     → see the shape
      2. rka_scan_workspace(folder_path + "/docs") → deep-scan a subdir
      3. rka_bootstrap_workspace(folder_path + "/docs") → ingest it

    Args:
        folder_path: Absolute path to the workspace folder
        max_depth: How many levels deep to show (default 2; 0 = top-level only)
    """
    import asyncio

    import stat
    from rka.infra.file_access import FileAccessPolicy, ScanBudget, scan_slot

    policy = FileAccessPolicy.host()
    root = policy.directory(folder_path)

    from rka.services.classify import DEFAULT_IGNORES

    ignores = set(DEFAULT_IGNORES)

    def _tree() -> list[dict]:
        budget = ScanBudget()
        if not 0 <= max_depth <= 8:
            raise ValueError("max_depth must be between 0 and 8")

        MAX_ENTRIES_PER_DIR = 200

        def _scan_dir(dirpath: Path, depth: int) -> dict:
            name = dirpath.name or str(dirpath)
            result: dict = {"name": name, "path": str(dirpath), "depth": depth}
            file_count = 0
            total_bytes = 0
            subdirs: list[dict] = []
            capped = False
            try:
                entry_count = 0
                with policy.entries(dirpath) as it:
                    for entry in it:
                        if not budget.check():
                            capped = True
                            break
                        budget.entries += 1
                        entry_count += 1
                        if entry_count > MAX_ENTRIES_PER_DIR:
                            capped = True
                            break
                        if entry.name.startswith(".") or entry.name in ignores:
                            continue
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if (
                            stat.S_ISLNK(info.st_mode)
                            or getattr(info, "st_file_attributes", 0) & 0x400
                        ):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if depth < max_depth:
                                subdirs.append(_scan_dir(dirpath / entry.name, depth + 1))
                            else:
                                subdirs.append(
                                    {
                                        "name": entry.name,
                                        "path": str(dirpath / entry.name),
                                        "depth": depth + 1,
                                        "file_count": "?",
                                        "size_mb": "?",
                                        "subdirs": [],
                                    }
                                )
                        elif stat.S_ISREG(info.st_mode):
                            budget.files += 1
                            file_count += 1
                            total_bytes += info.st_size
            except PermissionError:
                result["error"] = "permission denied"

            result["file_count"] = f"{file_count}+" if capped else file_count
            result["size_mb"] = "?" if capped else round(total_bytes / 1024 / 1024, 1)
            result["subdirs"] = subdirs
            if capped:
                result["capped"] = True
            total = file_count if isinstance(file_count, int) else MAX_ENTRIES_PER_DIR
            for sd in subdirs:
                fc = sd.get("total_files_recursive", sd.get("file_count", 0))
                if isinstance(fc, int):
                    total += fc
            result["total_files_recursive"] = total
            return result

        with scan_slot():
            return [_scan_dir(root, 0)]

    tree = await asyncio.to_thread(_tree)
    node = tree[0] if tree else {}

    def _render(n: dict, indent: int = 0) -> list[str]:
        prefix = "  " * indent
        fc = n.get("file_count", 0)
        sz = n.get("size_mb", 0)
        total = n.get("total_files_recursive", fc)
        if indent == 0:
            lines = [f"{n['path']}/  ({total} files observed; bounded by depth and scan limits)"]
        else:
            detail = f"{fc} files, {sz} MB" if fc != "?" else "not scanned yet"
            lines = [f"{prefix}{n['name']}/  ({detail})"]
        for sd in n.get("subdirs", []):
            lines.extend(_render(sd, indent + 1))
        return lines

    output_lines = _render(node)
    output_lines.append("")
    output_lines.append(
        "Tip: pick a subdirectory and run rka_execute(operation='scan_workspace', folder_path='<subdir>') "
        "to classify its files for ingestion."
    )
    return "\n".join(output_lines)


@tool(category="workspace")
async def rka_scan_workspace(
    folder_path: str,
    ignore_patterns: list[str] | None = None,
    max_file_size_mb: float = 50.0,
    use_llm: bool = True,
    *,
    project_id: str,
) -> str:
    """Deep-scan a workspace folder and classify files for ingestion.

    Call rka_scan_workspace_tree FIRST to see the directory structure,
    then call this tool on specific subdirectories. Do NOT call this on
    a large root folder (10K+ files) — it will be slow on external drives.

    File reading happens on the HOST (no Docker bind mount needed).

    Typical workflow:
      1. rka_scan_workspace_tree(root_path)        → overview
      2. rka_scan_workspace(root_path + "/docs")   → classify one subdir
      3. rka_bootstrap_workspace(root_path + "/docs") → ingest

    Args:
        folder_path: Absolute path to the folder to scan (prefer a subdirectory, not the root)
        ignore_patterns: Additional patterns to ignore (e.g. ["*.log", "*.json"])
        max_file_size_mb: Skip files larger than this (default: 50MB)
        use_llm: Ignored (LLM classification not available in host-side path)
    """
    import asyncio
    from rka.services.classify import DEFAULT_IGNORES

    from rka.infra.file_access import FileAccessPolicy

    policy = FileAccessPolicy.host()
    root = policy.directory(folder_path)

    ignores = set(DEFAULT_IGNORES)
    ignores.update(ignore_patterns or [])
    max_bytes = int(max_file_size_mb * 1024 * 1024)

    from rka.services.host_workspace import scan_host_files

    all_host_files, walk_budget = await asyncio.to_thread(
        scan_host_files,
        policy,
        root,
        ignores=ignores,
        max_bytes=max_bytes,
    )
    walk_timed_out = bool(walk_budget.stopped)
    walk_timeout_reason = walk_budget.stopped

    # Cap files sent to the API to avoid >1MB payloads. The summary
    # always reports the total count; only the first max_scan_files
    # are sent for classification + dedup. The user can narrow with
    # ignore_patterns to reach specific files.
    MAX_SCAN_FILES = 500
    truncated = len(all_host_files) > MAX_SCAN_FILES
    host_files = all_host_files[:MAX_SCAN_FILES]

    async with _client(project_id) as c:
        body = {
            "root_path": str(root),
            "files": host_files,
            "total_files_found": len(all_host_files),
            "ignore_patterns": list(ignores),
        }
        r = await c.post("/api/workspace/scan/from-host", json=body, timeout=120.0)
        _raise_with_detail(r)
        data = r.json()

    # Build a summary from ALL files (not just the sent subset)
    from collections import Counter

    cat_counts = Counter(f["category"] for f in all_host_files)
    target_counts = Counter(f["ingestion_target"] for f in all_host_files)
    total_size = sum(f["size_bytes"] for f in all_host_files)

    files = data.get("files", [])

    lines = [
        f"Scanned: {folder_path}",
        f"   Scan ID: {data.get('scan_id', 'n/a')} (not stored; bootstrap_review "
        "takes the id a bootstrap returns)",
        f"   Total files found: {len(all_host_files)}, sent to API: {len(host_files)}"
        + (f" (capped at {MAX_SCAN_FILES})" if truncated else ""),
        f"   Total size: {total_size / 1024 / 1024:.1f} MB",
    ]

    if walk_timed_out:
        lines.append(f"\n   WARNING: {walk_timeout_reason}")
    if walk_budget.skipped:
        lines.append(f"\n   WARNING: {walk_budget.skipped} oversized or unreadable files skipped")
    if truncated:
        lines.append(
            f"\n   NOTE: {len(all_host_files) - MAX_SCAN_FILES} files not shown. "
            f"Use ignore_patterns to narrow (e.g., ignore_patterns=['*.json'] "
            f"to skip data files)."
        )

    lines.append(f"\nBy category: {dict(cat_counts.most_common())}")
    lines.append(f"By ingestion target: {dict(target_counts.most_common())}")

    # Show per-file detail only for the manageable subset
    by_target: dict[str, list] = {}
    for f in files:
        target = f.get("ingestion_target", "skip")
        by_target.setdefault(target, []).append(f)

    MAX_FILES_PER_TARGET = 20
    for target, target_files in sorted(by_target.items()):
        count = target_counts.get(target, len(target_files))
        lines.append(f"\n{'─' * 40}")
        lines.append(f"Target: {target} ({count} files)")
        shown = target_files[:MAX_FILES_PER_TARGET]
        for f in shown:
            dup = " [DUP]" if f.get("is_duplicate") else ""
            llm = " [LLM]" if f.get("llm_classified") else ""
            tags = f", tags={f['proposed_tags']}" if f.get("proposed_tags") else ""
            title = f" — {f['title_suggestion']}" if f.get("title_suggestion") else ""
            lines.append(
                f"  • {f['relative_path']} [{f['category']}→{f['proposed_type']}]{tags}{title}{dup}{llm}"
            )
        if len(target_files) > MAX_FILES_PER_TARGET:
            lines.append(f"  ... and {len(target_files) - MAX_FILES_PER_TARGET} more")

    warnings = data.get("warnings", [])
    if warnings:
        lines.append(f"\nWarnings ({len(warnings)}):")
        for w in warnings[:10]:
            lines.append(f"  - {w}")

    lines.append(
        f"\nTo ingest, run rka_execute(operation='bootstrap_workspace', folder_path='{folder_path}')."
    )
    lines.append("Tip: use ignore_patterns=['*.json','*.csv','*.parquet'] to skip data files.")
    return "\n".join(lines)


@tool(category="workspace")
async def rka_bootstrap_workspace(
    folder_path: str,
    phase: str | None = None,
    override_tags: list[str] | None = None,
    skip_files: list[str] | None = None,
    use_llm: bool = True,
    dry_run: bool = False,
    *,
    project_id: str,
) -> str:
    """One-shot workspace bootstrap: scan + ingest all files in a folder.

    Call rka_scan_workspace_tree FIRST to pick the right subdirectory.
    Then call this on that subdirectory — not on a large root folder.

    File reading happens on the HOST (no Docker bind mount needed).
    Each file's content is sent individually to the REST API for storage.

    Args:
        folder_path: Absolute path to the folder to ingest (prefer a subdirectory)
        phase: Research phase to assign to all entries
        override_tags: Tags to add to all ingested entries
        skip_files: Relative paths of files to skip
        use_llm: Ignored in the host-side path (LLM classification deferred)
        dry_run: Preview what would be created without actually ingesting
    """
    import asyncio
    from rka.services.classify import DEFAULT_IGNORES

    # Step 1: Host-side scan (same logic as rka_scan_workspace)
    from rka.infra.file_access import FileAccessError, FileAccessPolicy, ScanBudget

    policy = FileAccessPolicy.host()
    root = policy.directory(folder_path)

    from rka.services.host_workspace import (
        scan_host_files,
        validate_host_manifest,
        read_host_content,
    )

    ignores = set(DEFAULT_IGNORES)
    host_files, scan_budget = await asyncio.to_thread(
        scan_host_files,
        policy,
        root,
        ignores=ignores,
        max_bytes=policy.max_bytes,
        skip_files=skip_files or [],
    )

    # Get a scan manifest from the server (dedup + scan_id)
    async with _client(project_id) as c:
        body = {
            "root_path": str(root),
            "files": host_files,
            "total_files_found": len(host_files),
        }
        r = await c.post("/api/workspace/scan/from-host", json=body, timeout=120.0)
        _raise_with_detail(r)
        manifest = r.json()

    validate_host_manifest(manifest, host_files)
    read_budget = ScanBudget()

    # Step 2: Host-side file reading + per-file ingest via content API
    scan_id = manifest.get("scan_id", "")
    tags = list(override_tags or [])
    total_processed = 0
    total_created = 0
    total_skipped = 0
    total_errors = 0
    result_items: list[dict] = []

    for sf in manifest.get("files", []):
        rel = sf.get("relative_path", "")
        if sf.get("is_duplicate"):
            total_skipped += 1
            continue
        if sf.get("ingestion_target") == "skip":
            total_skipped += 1
            continue
        total_processed += 1
        full_path = policy.relative_file(root, rel)
        cat = sf.get("category", "unknown")
        target = sf.get("ingestion_target", "skip")

        if dry_run:
            result_items.append(
                {
                    "relative_path": rel,
                    "category": cat,
                    "ingestion_target": target,
                    "success": True,
                    "entity_ids": [],
                    "entity_count": 0,
                }
            )
            total_created += 1
            continue

        try:
            content, content_type, metadata = await asyncio.to_thread(
                read_host_content,
                policy,
                root,
                sf,
                read_budget,
            )
        except FileAccessError as exc:
            total_errors += 1
            result_items.append(
                {
                    "relative_path": rel,
                    "category": cat,
                    "ingestion_target": target,
                    "success": False,
                    "error": str(exc),
                    "entity_ids": [],
                    "entity_count": 0,
                }
            )
            continue

        async with _client(project_id) as c:
            ingest_body = {
                "scan_id": scan_id,
                "relative_path": rel,
                "filename": sf.get("filename", full_path.name),
                "content": content,
                "content_type": content_type,
                "metadata": metadata,
                "tags": tags,
                "source": "pi",
                "phase": phase,
                "proposed_type": sf.get("proposed_type", "finding"),
                # Recorded in bootstrap_log: what bootstrap_review reads and
                # what makes a second run skip this file.
                "file_hash": sf.get("file_hash"),
                "category": cat,
            }
            try:
                r = await c.post(
                    "/api/workspace/ingest/with-content",
                    json=ingest_body,
                    timeout=60.0,
                )
                _raise_with_detail(r)
                ingest_result = r.json()
                result_items.append(ingest_result)
                if ingest_result.get("duplicate"):
                    total_skipped += 1
                    total_processed -= 1
                elif ingest_result.get("success"):
                    total_created += ingest_result.get("entity_count", 1)
                else:
                    total_errors += 1
            except Exception as exc:
                total_errors += 1
                result_items.append(
                    {
                        "relative_path": rel,
                        "category": cat,
                        "ingestion_target": target,
                        "success": False,
                        "error": str(exc)[:200],
                        "entity_ids": [],
                        "entity_count": 0,
                    }
                )

    result = {
        "scan_id": scan_id,
        "total_processed": total_processed,
        "total_created": total_created,
        "total_skipped": total_skipped,
        "total_errors": total_errors,
        "results": result_items,
    }

    # Format response
    prefix = "🔍 DRY RUN — " if dry_run else "✅ "
    lines = [
        f"{prefix}Bootstrap complete for {folder_path}",
        f"   Scan ID: {manifest['scan_id']}",
        f"   Processed: {result['total_processed']}, Created: {result['total_created']}, "
        f"Skipped: {result['total_skipped']}, Errors: {result['total_errors']}",
    ]

    if scan_budget.stopped:
        lines.append(f"WARNING: {scan_budget.stopped}")
    if scan_budget.skipped:
        lines.append(f"WARNING: {scan_budget.skipped} oversized or unreadable files skipped")

    # Show results grouped by category
    for item in result.get("results", []):
        if item.get("error") and not item.get("success"):
            lines.append(f"  ❌ {item['relative_path']}: {item['error']}")
        elif item.get("duplicate"):
            lines.append(f"  = {item['relative_path']}: already ingested, skipped")
        elif item.get("entity_ids"):
            lines.append(
                f"  ✓ {item['relative_path']} → {item['entity_count']} entries "
                f"({', '.join(item['entity_ids'][:3])}{'...' if len(item.get('entity_ids', [])) > 3 else ''})"
            )

    if not dry_run and total_created:
        lines.append(
            f"\n💡 Run rka_query(operation='bootstrap_review', id='{manifest['scan_id']}') "
            f"to get a summary for reorganization."
        )

    return "\n".join(lines)


@tool(category="workspace")
async def rka_review_bootstrap(scan_id: str, *, project_id: str) -> str:
    """Review a completed bootstrap for reorganization.

    Returns entry counts, singleton tags, entries needing attention,
    and suggested next actions. Use after rka_bootstrap_workspace.

    Args:
        scan_id: The scan ID from rka_bootstrap_workspace output
    """
    async with _client(project_id) as c:
        r = await c.get(f"/api/workspace/review/{scan_id}", timeout=60.0)
        _raise_with_detail(r)
        data = r.json()

    lines = [
        f"📋 Bootstrap Review — {data['scan_id']}",
        f"   Total entries created: {data['total_entries_created']}",
    ]

    if data.get("entries_by_type"):
        lines.append(f"\n📊 By type: {data['entries_by_type']}")
    if data.get("entries_by_category"):
        lines.append(f"📊 By source category: {data['entries_by_category']}")
    if data.get("all_tags"):
        lines.append(f"🏷️  Tags ({len(data['all_tags'])}): {', '.join(data['all_tags'][:20])}")
    if data.get("singleton_tags"):
        lines.append(f"⚠️  Singleton tags: {', '.join(data['singleton_tags'][:15])}")
    if data.get("needs_attention"):
        lines.append(
            f"🔍 Entries needing attention: {len(data['needs_attention'])} "
            f"({', '.join(data['needs_attention'][:5])})"
        )

    if data.get("suggestions"):
        lines.append("\n📌 Suggested next actions:")
        for s in data["suggestions"]:
            icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(s["priority"], "•")
            lines.append(f"  {icon} [{s['priority']}] {s['action']}")
            lines.append(f"     {s['details']}")

    if data.get("narrative"):
        lines.append(f"\n📝 Overview:\n{data['narrative']}")

    return "\n".join(lines)
