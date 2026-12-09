#!/usr/bin/env python3
"""Generate public synthetic fixtures with pinned old Core code, then upgrade.

No user database, home configuration, ports, embedding provider or Docker is
used. Historical schemas and write services run in separate subprocesses;
dependencies come from the current reviewed Core environment (not old locks).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINES = {
    "2.8.1": "5c7da7125dd6c0996b7e9a740c3fea35dbdcdfe0",
    # Last 2.9.0 source before the Core/Writer split; issue #158 reports
    # upgrading 2.9.0 to 3.0.0. The reporter's exact 2.9.0 SHA is unknown.
    "2.9.0": "0dc1842ca771962e6e07676b6de9a6abecd74ac9",
    # Tag v3.0.1, the previous release. v3.0.0 has the same migration set
    # (through 059), so it would exercise no additional upgrade step.
    "3.0.1": "cd260223de27b0e4890ae666272a88bcd1ffd7b1",
    # Tag v3.1.0 (migrations through 063). Its fixture holds literature whose
    # DOIs differ only in spelling, which migration 064 keeps apart (#269).
    "3.1.0": "8538cc130c379c102b12211e89692074c2647308",
}
FIXTURE_HASHES = {
    "2.8.1": "0536a12277478af44ff5f8efc660eaf6f8c008458649f6e89353f9a7f8060927",
    "2.9.0": "de066793548e0c8dbfb232b1dbbf422eaea3ae03a2eaf93ca4e23d19efcd3910",
    "3.0.1": "c929017eb5d4214bb3cc6c8e3de42da376d0f3fabf25378cc2567bc254923063",
    "3.1.0": "2641b9944ecfa5436146ea03c6144571a0cbd0fc64992a5c46d9b4c56329ddcc",
}
# Baselines whose fixture also seeds the records later migrations reshape:
# a mission with an accepted report and a pending one (062 adds execution
# provenance columns) and a failed embedding-index generation (060 rebuilds
# that table and copies its rows). Older fixtures stay byte-for-byte as
# reviewed, so their hashes do not move.
EXTRA_TABLES = {
    "3.0.1": ("missions", "embedding_index_state"),
    "3.1.0": ("literature",),
}
# Literature seeded by the 3.1.0 fixture, in creation order: four spellings
# of one DOI, which 3.1.0 stored as four records, one other DOI and none.
SEEDED_DOIS = (
    "10.1000/Synthetic-Amber",
    "https://doi.org/10.1000/synthetic-amber",
    "doi:10.1000/SYNTHETIC-AMBER",
    "  http://dx.doi.org/10.1000/synthetic-amber ",
    "10.1000/synthetic-solo",
    None,
)
# Columns added after a baseline; every historical row must read NULL there.
ADDED_COLUMNS = {
    "missions": (
        "executor_target",
        "executor_model",
        "workspace_ref",
        "base_commit_sha",
        "session_ref",
        "linked_experiment_id",
    ),
}
# Append-only ledgers created after a baseline: present, empty, guarded.
NEW_LEDGERS = {
    "journal_write_receipts": (
        "trg_journal_write_receipt_no_update",
        "trg_journal_write_receipt_no_delete",
    ),
    "execution_audits": (
        "trg_execution_audits_no_update",
        "trg_execution_audits_no_delete",
    ),
}
PROJECT = "prj_synthetic_upgrade"
TABLES = (
    "projects",
    "project_states",
    "journal",
    "decisions",
    "claims",
    "entity_links",
    "tags",
    "events",
    "audit_log",
)
STAMP = "2026-01-01T00:00:00Z"


def canonical_hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


@contextmanager
def connect(path):
    import sqlite_vec

    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)
    try:
        yield db
    finally:
        db.close()


def rows(db, table):
    return [dict(row) for row in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]


def actual_columns(path, table):
    with connect(path) as db:
        return {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}


def snapshot(path, extras=()):
    with connect(path) as db:
        result = {table: rows(db, table) for table in TABLES + tuple(extras)}
        result["migrations"] = [
            row[0] for row in db.execute("SELECT filename FROM schema_migrations ORDER BY filename")
        ]
        result["vectors"] = [
            (row[0], hashlib.sha256(row[1]).hexdigest())
            for row in db.execute("SELECT id, embedding FROM vec_claims ORDER BY id")
        ]
        result["metadata"] = rows(db, "embedding_metadata")
        result["foreign_keys"] = [tuple(row) for row in db.execute("PRAGMA foreign_key_check")]
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return result


async def seed(path, extras=()):
    # Fixed IDs only in this synthetic process, before importing old services.
    import itertools
    import rka.infra.ids as ids

    counter = itertools.count(1)
    ids.generate_id = lambda kind: (
        f"{ids._PREFIXES.get(kind, kind[:3])}_synthetic_{next(counter):06d}"
    )
    if extras:
        # Real IDs carry a 26-character ULID tail, and pack import re-keys an
        # ID embedded in text (such as a report's mission_id) only in that
        # shape. Keep the fixed counter, in that shape.
        ids.generate_id = lambda kind: f"{ids._PREFIXES.get(kind, kind[:3])}_{next(counter):026d}"
        # Report and completion stamps come from the service clock; pin it
        # (fixture generation only) so the report JSON is repeatable.
        import rka.services.base as base

        base._now = lambda: STAMP
    from rka.infra.database import Database
    from rka.models.project import ProjectCreate
    from rka.models.journal import JournalEntryCreate
    from rka.models.decision import DecisionCreate
    from rka.models.claim import ClaimCreate
    from rka.services.project import ProjectService
    from rka.services.notes import NoteService
    from rka.services.decisions import DecisionService
    from rka.services.claims import ClaimService

    assert not path.exists(), "Refuse to overwrite a fixture"
    db = Database(str(path))
    await db.connect()
    try:
        await db.initialize_schema()
        await db.initialize_phase2_schema()
        assert db._vec_loaded, "Real sqlite-vec required; do not silently skip"
        await ProjectService(db).create_project(
            ProjectCreate(id=PROJECT, name="Synthetic upgrade fixture")
        )
        notes = NoteService(db, project_id=PROJECT)
        original = await notes.create(
            JournalEntryCreate(
                content="Synthetic amber provenance observation.\n原始记录。",
                source="pi",
                type="note",
                verbatim_input="Original synthetic quotation.\r\n",
                tags=["synthetic", "upgrade"],
                confidence="tested",
            )
        )
        await notes.create(
            JournalEntryCreate(
                content="Synthetic amber replacement observation.",
                source="executor",
                type="note",
                supersedes=original.id,
            )
        )
        await notes.create(
            JournalEntryCreate(
                content="Synthetic directive: keep the dataset local.",
                source="pi",
                type="directive",
            )
        )
        await DecisionService(db, project_id=PROJECT).create(
            DecisionCreate(
                question="Synthetic amber decision?",
                phase="evaluation",
                decided_by="pi",
                rationale="Synthetic rationale.",
                related_journal=[original.id],
            )
        )
        claim = await ClaimService(db, project_id=PROJECT).create(
            ClaimCreate(
                content="Synthetic amber evidence.",
                source_entry_id=original.id,
                claim_type="evidence",
                confidence=0.75,
            )
        )
        # Deliberately synthetic vectors, not model inference or a semantic
        # accuracy test. Exercise preservation of a populated legacy vec index.
        vector = struct.pack("<768f", 1.0, *([0.0] * 767))
        vector_columns = {row["name"] for row in await db.fetchall("PRAGMA table_info(vec_claims)")}
        if "project_id" in vector_columns:
            await db.execute(
                "INSERT INTO vec_claims(id, project_id, embedding) VALUES (?, ?, ?)",
                [claim.id, PROJECT, vector],
            )
        else:
            await db.execute(
                "INSERT INTO vec_claims(id, embedding) VALUES (?, ?)", [claim.id, vector]
            )
        await db.execute(
            """INSERT INTO embedding_metadata
               (project_id, entity_type, entity_id, content_hash, model_name, dimensions)
               VALUES (?, 'claim', ?, ?, 'nomic-ai/nomic-embed-text-v1.5', 768)""",
            [PROJECT, claim.id, hashlib.sha256(claim.content.encode()).hexdigest()],
        )
        if "missions" in extras:
            from rka.models.mission import MissionCreate, MissionReportCreate, MissionTask
            from rka.services.missions import MissionService

            missions = MissionService(db, project_id=PROJECT)
            reported = await missions.create(
                MissionCreate(
                    phase="evaluation",
                    objective="Synthetic amber mission with an accepted report.",
                    tasks=[MissionTask(description="Synthetic task.")],
                    acceptance_criteria="Synthetic criteria.",
                ),
                actor="brain",
            )
            await missions.submit_report(
                reported.id,
                MissionReportCreate(
                    summary="Synthetic amber report summary.",
                    tasks_completed=["Synthetic task."],
                    findings=["Synthetic amber finding."],
                    codebase_state="Synthetic state.",
                ),
                actor="executor",
            )
            await missions.create(
                MissionCreate(
                    phase="evaluation",
                    objective="Synthetic pending follow-up mission.",
                    depends_on=reported.id,
                ),
                actor="brain",
            )
        if "literature" in extras:
            from rka.models.literature import LiteratureCreate
            from rka.services.literature import LiteratureService

            literature = LiteratureService(db, project_id=PROJECT)
            for index, doi in enumerate(SEEDED_DOIS):
                await literature.create(
                    LiteratureCreate(title=f"Synthetic amber paper {index}", doi=doi, added_by="pi")
                )
        if "embedding_index_state" in extras:
            # A failed generation with an error message: every column of the
            # singleton is non-default, so the 060 copy is checked in full.
            await db.execute(
                """INSERT INTO embedding_index_state
                   (singleton, generation, space_signature, model_name,
                    dimensions, status, last_error, updated_at)
                   VALUES (1, 2, 'synthetic-space-signature-v1',
                           'nomic-ai/nomic-embed-text-v1.5', 768, 'failed',
                           'Synthetic interrupted backfill.', ?)""",
                [STAMP],
            )
        # Canonical timestamps make the fixture's logical data hash repeatable.
        # This normalization is fixture generation, never a production migration.
        for table in TABLES + ("embedding_metadata", "schema_migrations") + tuple(extras):
            columns = await db.fetchall(f'PRAGMA table_info("{table}")')
            for column in columns:
                name = column["name"]
                if name in {"created_at", "updated_at", "applied_at", "timestamp"}:
                    await db.execute(
                        f'UPDATE "{table}" SET "{name}" = ? WHERE "{name}" IS NOT NULL', [STAMP]
                    )
        await db.commit()
    finally:
        await db.close()


def schema(path):
    """Compare actual columns, constraints, indexes and triggers, not ledger counts."""
    with connect(path) as db:
        result = {}
        for item in db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY name"):
            kind, name, table, sql = item
            if name.startswith(("sqlite_", "fts_", "vec_")):
                continue
            if kind == "table":
                result[name] = {
                    "columns": [tuple(row) for row in db.execute(f'PRAGMA table_info("{name}")')],
                    "foreign_keys": sorted(
                        tuple(row) for row in db.execute(f'PRAGMA foreign_key_list("{name}")')
                    ),
                    "sql": " ".join((sql or "").replace('"', "").split()),
                }
            elif kind in {"index", "trigger"}:
                result[name] = {
                    "type": kind,
                    "table": table,
                    "sql": " ".join((sql or "").replace('"', "").split()),
                }
        return result


async def upgrade(path):
    from rka.infra.database import Database

    db = Database(str(path))
    await db.connect()
    try:
        await db.initialize_schema()
        await db.initialize_phase2_schema()
        assert db._vec_loaded
        assert await db.run_migrations() == 0
        assert not await db.fetchall("PRAGMA foreign_key_check")
        assert (
            await db.fetchone("SELECT id FROM fts_journal WHERE fts_journal MATCH 'amber'")
            is not None
        )
        for table in ("fts_claims", "fts_decisions"):
            assert await db.fetchone(f"SELECT id FROM {table} WHERE {table} MATCH 'amber'")
        vector = struct.pack("<768f", 1.0, *([0.0] * 767))
        matches = await db.fetchall(
            "SELECT id FROM vec_claims WHERE embedding MATCH ? AND project_id = ? AND k = 1",
            [vector, PROJECT],
        )
        claim = await db.fetchone("SELECT id FROM claims WHERE project_id = ?", [PROJECT])
        assert [row["id"] for row in matches] == [claim["id"]]
        assert not await db.fetchall(
            "SELECT id FROM vec_claims WHERE embedding MATCH ? AND project_id = ? AND k = 1",
            [vector, "proj_default"],
        )
    finally:
        await db.close()


async def fresh(path):
    from rka.infra.database import Database

    db = Database(str(path))
    await db.connect()
    try:
        await db.initialize_schema()
        await db.initialize_phase2_schema()
    finally:
        await db.close()


def verify_normalized_dois(path, before, after):
    """Migration 064: every record kept, one holder per DOI, the rest reported."""
    from rka.infra.doi import normalize_doi
    from rka.services.maintenance import MaintenanceService

    assert [row["doi"] for row in before] == list(SEEDED_DOIS), "fixture lacks the DOI variants"
    with connect(path) as db:
        indexes = {
            row["name"]: row["sql"]
            for row in db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'literature'"
            )
        }
    # The exact-spelling index stays beside the normalised one.
    for name in ("idx_literature_project_doi", "idx_literature_project_doi_normalized"):
        assert "UNIQUE" in (indexes.get(name) or ""), f"upgraded literature lacks {name}"
    assert "idx_literature_unassigned_doi" in indexes
    holders = {}
    for row in sorted(after, key=lambda row: (row["created_at"], row["id"])):
        normalized = normalize_doi(row["doi"])
        expected = normalized if normalized is not None and normalized not in holders else None
        if expected is not None:
            holders[normalized] = row["id"]
        assert row["doi_normalized"] == expected, (row["id"], row["doi"], row["doi_normalized"])
    expected_collisions = sorted(
        row["id"] for row in after if row["doi"] is not None and row["doi_normalized"] is None
    )
    assert len(expected_collisions) == 3

    async def reported():
        from rka.infra.database import Database

        db = Database(str(path))
        await db.connect()
        try:
            manifest = await MaintenanceService(db, project_id=PROJECT).get_pending_maintenance()
        finally:
            await db.close()
        return manifest["categories"]["literature_doi_collisions"]["collisions"]

    collisions = asyncio.run(reported())
    assert sorted(item["id"] for item in collisions) == expected_collisions
    assert {item["held_by"] for item in collisions} == {holders[normalize_doi(SEEDED_DOIS[0])]}


def historical_process(source, version, command, path, env):
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--historical-source",
            str(source),
            "--mode",
            command,
            "--database",
            str(path),
            "--baseline",
            version,
        ],
        env=env,
        cwd=source,
        check=True,
        timeout=120,
    )


def verify(root, report_dir):
    sys.path.insert(0, str(root))
    from rka.infra.sqlite_backup import backup_sqlite_database

    reports = []
    with tempfile.TemporaryDirectory(prefix="rka-historical-upgrade-") as temp:
        temporary = Path(temp)
        env = {
            **os.environ,
            "RKA_DATA_DIR": str(temporary / "data"),
            "XDG_CONFIG_HOME": str(temporary / "config"),
            "RKA_EMBEDDINGS_ENABLED": "false",
            "RKA_LLM_ENABLED": "false",
            "RKA_API_URL": "http://127.0.0.1:1",
            "HF_HUB_OFFLINE": "1",
        }
        fresh_db = temporary / "fresh.db"
        asyncio.run(fresh(fresh_db))
        expected_schema = schema(fresh_db)
        for version, commit in BASELINES.items():
            source = temporary / version
            source.mkdir()
            archive = subprocess.run(
                ["git", "-C", str(root), "archive", commit, "rka"], check=True, capture_output=True
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
                bundle.extractall(source, filter="data")
            original = source / "synthetic.db"
            extras = EXTRA_TABLES.get(version, ())
            historical_process(source, version, "seed", original, env)
            before = snapshot(original, extras)
            assert canonical_hash(before) == FIXTURE_HASHES[version], (
                f"{version}: synthetic fixture changed; review its provenance before accepting a new hash"
            )
            assert not before["foreign_keys"]
            backup = source / "backup.db"
            target = source / "upgraded.db"
            backup_sqlite_database(original, backup)
            backup_sqlite_database(backup, target)
            asyncio.run(upgrade(target))
            after = snapshot(target, extras)
            for table in TABLES + extras:
                projected = [
                    {key: row[key] for key in old}
                    for old, row in zip(before[table], after[table], strict=True)
                ]
                assert projected == before[table], (
                    f"{version}: historical values changed in {table}"
                )
            for table in extras:
                for name in ADDED_COLUMNS.get(table, ()):
                    assert name in actual_columns(target, table), (
                        f"{version}: upgraded {table} lacks the new column {name}"
                    )
                    for row in after[table]:
                        assert row[name] is None, (
                            f"{version}: new column {table}.{name} is not NULL on a historical row"
                        )
            if "embedding_index_state" in extras:
                assert before["embedding_index_state"], "fixture lacks an index-state row"
                assert after["embedding_index_state"] == before["embedding_index_state"]
            if "missions" in extras:
                assert any(row["report"] for row in before["missions"])
            if "literature" in extras:
                verify_normalized_dois(target, before["literature"], after["literature"])
            assert before["vectors"] == after["vectors"]
            for old, row in zip(before["metadata"], after["metadata"], strict=True):
                assert {key: row[key] for key in old} == old
            actual_schema = schema(target)
            with connect(target) as db:
                for ledger, triggers in NEW_LEDGERS.items():
                    assert ledger in actual_schema, f"{version}: upgraded database lacks {ledger}"
                    assert db.execute(f'SELECT count(*) FROM "{ledger}"').fetchone()[0] == 0, (
                        f"{version}: {ledger} is not empty after the upgrade"
                    )
                    for trigger in triggers:
                        found = actual_schema.get(trigger, {})
                        assert found.get("type") == "trigger" and found.get("table") == ledger, (
                            f"{version}: {ledger} lacks the trigger {trigger}"
                        )
            differences = sorted(
                key
                for key in expected_schema.keys() | actual_schema.keys()
                if expected_schema.get(key) != actual_schema.get(key)
            )
            # Historical event-table rebuilds omit these two optimization
            # indexes on a first boot. schema.sql restores them on a later
            # boot. Pin the only allowed difference, including its exact SQL;
            # no missing constraint, FK, trigger or other index is tolerated.
            expected_restart_indexes = {
                "idx_events_caused_by": "CREATE INDEX idx_events_caused_by ON events(caused_by_event)",
                "idx_events_phase": "CREATE INDEX idx_events_phase ON events(phase)",
            }
            assert set(differences) == set(expected_restart_indexes), (
                f"{version}: unexpected fresh/upgraded schema differences: {differences}"
            )
            for name, sql in expected_restart_indexes.items():
                assert name not in expected_schema
                assert actual_schema[name] == {"type": "index", "table": "events", "sql": sql}
            restarted_fresh = source / "restarted-fresh.db"
            backup_sqlite_database(fresh_db, restarted_fresh)
            asyncio.run(fresh(restarted_fresh))
            assert schema(restarted_fresh) == actual_schema
            # Compare every migration name and the exact post-upgrade row state
            # after another full startup, not just run_migrations's return count.
            assert after["migrations"] == snapshot(fresh_db)["migrations"]
            asyncio.run(upgrade(target))
            assert snapshot(target, extras) == after, f"{version}: non-idempotent second startup"
            recovery_report = source / "recovery.json"
            subprocess.run(
                [
                    sys.executable,
                    str(root / "scripts/core_recovery_smoke.py"),
                    "--source-db",
                    str(target),
                    "--project-id",
                    PROJECT,
                    "--report",
                    str(recovery_report),
                ],
                check=True,
                env=env,
                cwd=root,
                timeout=180,
            )
            recovery = json.loads(recovery_report.read_text())
            assert recovery["passed"]
            restored = source / "restored.db"
            shutil.copyfile(backup, restored)
            assert restored.read_bytes() == backup.read_bytes()
            # Reopen the restored database with the pinned old runtime.
            historical_process(source, version, "reopen", restored, env)
            assert snapshot(restored, extras) == before, (
                f"{version}: old-runtime rollback changed data"
            )
            assert snapshot(original, extras) == before, (
                "Source fixture was modified during upgrade"
            )
            report = {
                "version": version,
                "historical_commit": commit,
                "passed": True,
                "fixture_logical_sha256": canonical_hash(before),
                "fixture_file_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
                "source_archive_sha256": hashlib.sha256(archive).hexdigest(),
                "rows": {table: len(before[table]) for table in TABLES + extras},
                "old_migrations": before["migrations"],
                "added_migrations": sorted(set(after["migrations"]) - set(before["migrations"])),
                "schema_differences": differences,
                "legacy_vectors_preserved": len(before["vectors"]),
                "idempotent": True,
                "old_runtime_restore": True,
                "pack_round_trip": recovery["passed"],
            }
            reports.append(report)
            print(f"Historical {version} upgrade / recovery passed.", flush=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "historical-upgrades.json").write_text(
        json.dumps(
            {"schema": "rka-historical-upgrades/v1", "passed": True, "fixtures": reports}, indent=2
        )
        + "\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path)
    parser.add_argument("--historical-source", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--database", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--mode", choices=["seed", "reopen"], help=argparse.SUPPRESS)
    parser.add_argument("--baseline", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.historical_source:
        sys.path.insert(0, str(args.historical_source))
        import rka

        assert Path(rka.__file__).resolve().is_relative_to(args.historical_source.resolve())
        # The pinned checkout must be the baseline it is filed under, and never
        # the current tree (whose version is not a baseline).
        assert rka.__version__ == args.baseline, (rka.__version__, args.baseline)
        if args.mode == "seed":
            asyncio.run(seed(args.database, EXTRA_TABLES.get(args.baseline, ())))
        else:
            asyncio.run(fresh(args.database))
        return
    if not args.report_dir:
        parser.error("--report-dir is required")
    verify(ROOT, args.report_dir)


if __name__ == "__main__":
    main()
