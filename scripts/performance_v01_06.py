"""Reproducible SQLite and installed-host performance runs for V01-06."""

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import psutil

from performance_samples import mixed_document, sample

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("AI_NOTES_PERFORMANCE_EVIDENCE", ROOT / "artifacts/v01-06"))


def save(filename, record):
    (OUT / filename).write_text(json.dumps(record, indent=2), encoding="utf-8")


def measure(action):
    start = time.perf_counter()
    result = action()
    return result, (time.perf_counter() - start) * 1000


def resources(db, engine):
    def size(path):
        return path.stat().st_size if path.exists() else 0

    return {
        "processes": sample(psutil.Process()),
        "database_bytes": size(db),
        "wal_bytes": size(db.with_name(db.name + "-wal")),
        "checked_out": engine.pool.checkedout(),
        "checked_in": engine.pool.checkedin(),
    }


class Events(logging.Handler):
    def __init__(self):
        super().__init__()
        self.items = []

    def emit(self, record):
        self.items.append(json.loads(record.getMessage()))


def migrations(run, root, snapshot, results):
    from database.engine import open_database
    from database.errors import DatabaseError
    from notes.service import NoteService

    migration_scripts = root / f"scripts-{run}"
    shutil.copytree(ROOT / "backend/migrations", migration_scripts, ignore=shutil.ignore_patterns("__pycache__"))
    revision = migration_scripts / "versions" / "test_0002.py"
    content = """from alembic import op
import sqlalchemy as sa
revision = '0002_perf'
down_revision = '0001_notes'
branch_labels = depends_on = None
def upgrade():
    op.create_table('perf_test', sa.Column('id', sa.Integer(), primary_key=True))
"""
    for fails in (False, True):
        scenario = root / f"migration-{run}-{fails}"
        with open_database(scenario) as sessions:
            service = NoteService(sessions)
            notes = [service.create("合成迁移样本", snapshot) for _ in range(20)]
        db = scenario / "data/notes.sqlite3"
        before = db.stat().st_size
        capture = Events()
        logger = logging.getLogger("ai_notes_diagnostics")
        logger.setLevel(logging.INFO)
        revision.write_text(content + ("    raise RuntimeError('after DDL')\n" if fails else ""), encoding="utf-8")
        logger.addHandler(capture)
        start = time.perf_counter()
        try:
            with open_database(scenario, migrations=migration_scripts) as sessions:
                assert not fails
                service = NoteService(sessions)
                assert service.read(notes[-1].id) == notes[-1]
        except DatabaseError as error:
            assert fails and error.code == "migration_failed"
            marker = json.loads((scenario / "backups/migration-state.json").read_text())
            assert marker["phase"] == "restored"
        finally:
            logger.removeHandler(capture)
        results.append({
            "run": run, "failure_injected": fails, "database_before_bytes": before,
            "database_after_bytes": db.stat().st_size, "events": capture.items,
            "total_elapsed_ms": (time.perf_counter() - start) * 1000,
        })


def database():
    sys.path.insert(0, str(ROOT / "backend"))
    import sqlite3

    from database.engine import open_database
    from notes import repository
    from notes.service import NoteService, timestamp, validated_snapshot

    results = {"sqlite": sqlite3.sqlite_version, "groups": [], "migrations": []}
    with tempfile.TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as temporary:
        root = Path(temporary)
        profile = root / "write-load"
        db = profile / "data/notes.sqlite3"
        with open_database(profile) as sessions:
            service = NoteService(sessions)
            engine = sessions.kw["bind"]
            for size in (1000, 10000, 50000):
                doc, count = mixed_document(size)
                input_data = {"version": 1, "document": doc}
                note = service.create("合成性能文档", input_data)
                samples = []
                independent = []
                before = resources(db, engine)
                for step in range(34):
                    document = {**doc, "content": [*doc["content"][:-1], {
                        "type": "paragraph", "content": [{"type": "text", "text": str(step)}]
                    }]}
                    payload = {"version": 1, "document": document}
                    saved, elapsed = measure(lambda: service.update(note.id, note.revision, payload))
                    assert saved.revision == note.revision + 1
                    confirmed = service.read(note.id)
                    assert confirmed == saved and confirmed.snapshot.document == document
                    assert engine.pool.checkedout() == 0
                    samples.append({
                        "revision": saved.revision, "complete_service_update_ms": elapsed,
                        "connection_checked_out_after_read": engine.pool.checkedout(),
                    })
                    note = saved
                for _ in range(20):
                    snapshot, validation = measure(lambda: validated_snapshot(input_data))
                    _, json_ms = measure(lambda: json.dumps(snapshot.document, ensure_ascii=True))
                    with sessions() as session:
                        persisted, query = measure(lambda: repository.get(session, note.id))
                        assert persisted.revision == note.revision
                    with sessions() as session:
                        changed, update = measure(
                            lambda: repository.update_content(
                                session, note.id, note.revision, snapshot, timestamp()
                            )
                        )
                        assert changed == 1
                        _, commit = measure(session.commit)
                    after = service.read(note.id)
                    assert after.revision == note.revision + 1
                    assert after.snapshot.model_dump() == input_data
                    assert engine.pool.checkedout() == 0
                    note = after
                    independent.append({
                        "validation_ms": validation, "json_encode_ms": json_ms,
                        "orm_query_ms": query, "conditional_sqlalchemy_update_ms": update,
                        "commit_ms": commit, "revision": note.revision,
                    })
                results["groups"].append({
                    "characters": count, "service": samples, "isolated_phases": independent,
                    "before": before, "after": resources(db, engine),
                })
            time.sleep(5)
            results["after_rest"] = resources(db, engine)
        for run in range(1, 4):
            migrations(run, root, input_data, results["migrations"])
        save("database-performance.json", results)


def startup():
    sys.path.insert(0, str(ROOT / "tests/desktop"))
    import sqlite3

    from playwright.sync_api import expect, sync_playwright
    from test_database_install import APP, launch

    results = {"installed_host_sha256": hashlib.sha256(APP.read_bytes()).hexdigest(), "runs": []}
    with tempfile.TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as temporary:
        root = Path(temporary)
        profile = root / "重复 启动数据库"
        diagnostics = profile / "diagnostics.jsonl"
        with sync_playwright() as pw:
            for run in range(11):
                with launch(pw, profile, root / f"webview-{run}") as (process, page, start, version):
                    results["webview"] = version
                    expect(page.locator(".brand")).to_be_visible()
                    ui = time.perf_counter() - start
                    page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=15000)
                    ready = time.perf_counter() - start
                    expect(page.get_by_role("textbox", name="笔记正文")).to_be_editable()
                    editor = time.perf_counter() - start
                    page.get_by_role("button", name="系统诊断").click()
                    page.get_by_role("button", name="检查连接").click()
                    page.get_by_text("连接成功，后端请求 ID：", exact=False).wait_for()
                    connection = time.perf_counter() - start
                    page.keyboard.press("Escape")
                    db_log = [json.loads(line) for line in diagnostics.read_text().splitlines()]
                    duration = [row for row in db_log if row["event"] == "database_ready"][-1]
                    item = {
                        "run": run, "profile": "first_creation" if run == 0 else "existing",
                        "ui_visible_s": ui, "backend_ready_s": ready, "editor_editable_s": editor,
                        "connection_s": connection, "database_ready_ms": duration["elapsed_ms"],
                    }
                    if run == 10:
                        host = psutil.Process(process.pid)
                        time.sleep(30)
                        item["idle_before"] = sample(host)
                        time.sleep(5)
                        item["idle_after"] = sample(host)
                        item["idle_seconds"] = 5
                    results["runs"].append(item)
                    save("startup-performance.json", results)
                if run == 0:
                    # Controlled fixture to ensure the 10 existing runs open a nonempty notes table.
                    db = sqlite3.connect(profile / "data/notes.sqlite3")
                    try:
                        doc, _ = mixed_document(1000)
                        db.execute("INSERT INTO notes VALUES (?,?,?,?,?,?,?)", (
                            "00000000-0000-4000-8000-000000000006", "合成启动样本",
                            json.dumps(doc), 1, 1, "2026-12-12T00:00:00.000000Z",
                            "2026-12-12T00:00:00.000000Z",
                        ))
                        db.commit()
                    finally:
                        db.close()
                print(f"Completed installed startup {run}/10", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("database", "startup"))
    args = parser.parse_args()
    (database if args.mode == "database" else startup)()
