"""V01-07 installed and SQLite performance with isolated synthetic data."""

import argparse
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import psutil

from performance_samples import mixed_document, sample
from performance_v01_06 import Events, measure, save

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("AI_NOTES_PERFORMANCE_EVIDENCE", ROOT / "artifacts/v01-07"))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend/tests"))
sys.path.insert(0, str(ROOT / "tests/desktop"))
NOW = "2026-12-13T00:00:00.000000Z"


def seed(path, count):
    from database.engine import open_database

    groups = [f"10000000-0000-4000-8000-{index:012d}" for index in range(max(1, count // 100))]
    doc = json.dumps(mixed_document(1000)[0])
    with open_database(path) as sessions:
        with sessions.begin() as session:
            connection = session.connection()
            connection.exec_driver_sql(
                "INSERT INTO folders VALUES (?,?,?,?,?)",
                [(group, None, f"分组 {index:03}", NOW, NOW) for index, group in enumerate(groups)],
            )
            connection.exec_driver_sql(
                "INSERT INTO notes VALUES (?,?,?,?,?,?,?,?)",
                [
                    (f"00000000-0000-4000-8000-{i:012d}", f"样本 {i:05}", doc, 1, 1, NOW, NOW,
                     groups[i * len(groups) // count])
                    for i in range(count)
                ],
            )


def database():
    from sqlalchemy import event
    from database.engine import open_database
    from notes.service import NoteService
    from test_database import seed_historical

    result = {"sqlite": sqlite3.sqlite_version, "navigation": {}, "migrations": [], "service_saves": []}
    with tempfile.TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        for count in (100, 1000, 5000):
            path = root / str(count)
            seed(path, count)
            with open_database(path) as sessions:
                queries = []
                engine = sessions.kw["bind"]

                def query(_, __, sql, *args):
                    if sql.lstrip().upper().startswith("SELECT"):
                        queries.append(sql)

                event.listen(engine, "before_cursor_execute", query)
                notes = NoteService(sessions)
                record = []
                for _ in range(10):
                    queries.clear()
                    nav, elapsed = measure(notes.navigation)
                    assert len(nav["notes"]) == count and len(queries) == 2
                    assert all("notes.content" not in sql for sql in queries)
                    assert engine.pool.checkedout() == 0
                    record.append(elapsed)
                queries.clear()
                opened, read_ms = measure(lambda: notes.read(nav["notes"][0]["id"]))
                assert opened.snapshot.document and len(queries) == 1
                result["navigation"][count] = {
                    "service_ms": record, "queries": 2, "body_read_ms": read_ms, "body_queries": 1,
                    "database_bytes": (path / "data/notes.sqlite3").stat().st_size,
                }
                if count == 100:
                    for size in (1000, 10000, 50000):
                        doc, chars = mixed_document(size)
                        records = []
                        for run in range(34):
                            document = {**doc, "content": [*doc["content"][:-1], {
                                "type": "paragraph", "content": [{"type": "text", "text": str(run)}],
                            }]}
                            written, elapsed = measure(lambda: notes.update(
                                opened.id, opened.revision, {"version": 1, "document": document}
                            ))
                            assert written.revision == opened.revision + 1
                            assert notes.read(opened.id) == written and engine.pool.checkedout() == 0
                            opened = written
                            records.append(elapsed)
                        result["service_saves"].append({"characters": chars, "ms": records})
        for run in range(3):
            path = root / f"migration-{run}"
            original = seed_historical(path)
            logger = logging.getLogger("ai_notes_diagnostics")
            logger.setLevel(logging.INFO)
            handler = Events()
            logger.addHandler(handler)
            started = time.perf_counter()
            try:
                with open_database(path) as sessions:
                    assert NoteService(sessions).read(original.id) == original
                result["migrations"].append({
                    "ms": (time.perf_counter() - started) * 1000,
                    "events": handler.items,
                })
            finally:
                logger.removeHandler(handler)
        save("database-performance.json", result)


def installed():
    from playwright.sync_api import expect, sync_playwright
    from test_database_install import APP, launch
    from test_ready_shutdown import digest, request_close

    def ipc(page, op, **data):
        return page.evaluate("(operation) => window.__TAURI_INTERNALS__.invoke('workspace_request', {operation})",
                             {"op": op, **data})

    def call_seed(path, count):
        python = ROOT / "backend/.venv/Scripts/python.exe"
        subprocess.run([str(python), __file__, "seed", str(path), str(count)], check=True)

    data = {"installed_host_sha256": digest(APP), "runs": [], "large_library": {}}
    with tempfile.TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        profile = root / "startup"
        with sync_playwright() as pw:
            for run in range(11):
                with launch(pw, profile, root / f"webview-{run}") as (host, page, start, version):
                    expect(page.locator(".brand")).to_be_visible()
                    ui = time.perf_counter() - start
                    page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=15000)
                    ready = time.perf_counter() - start
                    editor_time = None
                    if run:
                        expect(page.get_by_role("textbox", name="笔记正文")).to_be_editable()
                        editor_time = time.perf_counter() - start
                    page.get_by_role("button", name="系统诊断").click()
                    page.get_by_role("button", name="检查连接").click()
                    page.get_by_text("连接成功，后端请求 ID：", exact=False).wait_for()
                    connection = time.perf_counter() - start
                    page.keyboard.press("Escape")
                    db_log = [json.loads(line) for line in (profile / "diagnostics.jsonl").read_text().splitlines()]
                    row = {
                        "run": run, "profile": "first_creation" if run == 0 else "existing",
                        "ui_visible_s": ui, "backend_ready_s": ready, "editor_editable_s": editor_time,
                        "connection_s": connection, "webview": version,
                        "database_ready_ms": [entry["elapsed_ms"] for entry in db_log if entry["event"] == "database_ready"][-1],
                    }
                    if run == 10:
                        process = psutil.Process(host.pid)
                        time.sleep(30)
                        row["idle_before"] = sample(process)
                        time.sleep(5)
                        row["idle_after"] = sample(process)
                        row["idle_seconds"] = 5
                    data["runs"].append(row)
                    save("startup-performance.json", data)
                if run == 0:
                    with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db, db:
                        db.execute("INSERT INTO notes VALUES (?,?,?,?,?,?,?,NULL)", (
                            "00000000-0000-4000-8000-000000000006", "合成启动样本",
                            json.dumps(mixed_document(1000)[0]), 1, 1, NOW, NOW,
                        ))
                print(f"startup {run}/10", flush=True)

            for count in (100, 1000, 5000):
                profile = root / str(count)
                call_seed(profile, count)
                with launch(pw, profile, root / f"load-webview-{count}") as (host, page, _, _):
                    editor = page.get_by_role("textbox", name="笔记正文")
                    expect(editor).to_be_editable()
                    process = psutil.Process(host.pid)
                    db_path = profile / "data/notes.sqlite3"
                    result = {"nav_ipc_ms": [], "database_before_bytes": db_path.stat().st_size, "before": sample(process)}
                    for _ in range(10):
                        nav, elapsed = measure(lambda: ipc(page, "navigation"))
                        assert len(nav["notes"]) == count and "snapshot" not in nav["notes"][0]
                        result["nav_ipc_ms"].append(elapsed)
                    first = nav["notes"][0]
                    record, result["body_ipc_ms"] = measure(lambda: ipc(page, "read_note", id=first["id"]))
                    assert record["snapshot"]["document"]["type"] == "doc"
                    if count == 5000:
                        result["switches"] = []
                        for index in range(1, 106):
                            if index == 100:
                                _, result["expand_ms"] = measure(
                                    lambda: page.get_by_role("button", name="分组 001", exact=True).click()
                                )
                            item = nav["notes"][index]
                            def change():
                                page.get_by_role("button", name=item["title"], exact=True).click()
                                expect(page.locator("main")).to_have_attribute("data-note-id", item["id"])
                                expect(editor).to_be_editable()
                            _, elapsed = measure(change)
                            result["switches"].append(elapsed)
                        result["saves"] = []
                        target = nav["notes"][105]["id"]
                        revision = 1
                        for size in (1000, 10000, 50000):
                            body, characters = mixed_document(size)
                            times = []
                            for run in range(10):
                                body["content"][-1] = {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": f"合成标记 {size}/{run}"}],
                                }
                                editor.evaluate("(el, body) => el.editor.commands.setContent(body, {emitUpdate: true})", body)
                                expect(page.locator(".editor-session")).to_contain_text("未保存")
                                revision += 1
                                def commit():
                                    page.keyboard.press("Control+s")
                                    expect(page.locator(".editor-session")).to_contain_text(f"修订 {revision}")
                                    expect(page.locator(".editor-session")).to_contain_text("已保存")
                                _, elapsed = measure(commit)
                                with closing(sqlite3.connect(db_path)) as db:
                                    stored, rev = db.execute("SELECT content, revision FROM notes WHERE id=?", (target,)).fetchone()
                                    assert rev == revision and json.loads(stored)["content"][-1] == body["content"][-1]
                                times.append(elapsed)
                            result["saves"].append({"characters": characters, "ctrl_s_to_saved_ms": times})
                        result["operations_ms"] = []
                        for index in range(20):
                            def operations():
                                folder = ipc(page, "create_folder", body={"name": f"性能 {index}"})
                                sub = ipc(page, "create_folder", body={"name": "子层", "parent_id": folder["id"]})
                                item = ipc(page, "create_note", body={"folder_id": sub["id"]})
                                changed = ipc(page, "patch_note", id=item["id"], body={"title": "完成"})
                                assert changed["id"] == item["id"] and changed["title"] == "完成"
                                moved = ipc(page, "patch_folder", id=folder["id"], body={"parent_id": first["folder_id"]})
                                assert moved["parent_id"] == first["folder_id"]
                                preview = ipc(page, "preview_folder", id=folder["id"])
                                assert (preview["note_count"], preview["folder_count"]) == (1, 2)
                                ipc(page, "delete_folder", id=folder["id"], body={"confirmation": preview["confirmation"]})
                                with closing(sqlite3.connect(db_path, timeout=1)) as db:
                                    assert db.execute("SELECT count(*) FROM notes WHERE id=?", (item["id"],)).fetchone() == (0,)
                                    db.execute("BEGIN IMMEDIATE")
                                    db.rollback()
                            _, elapsed = measure(operations)
                            result["operations_ms"].append(elapsed)
                    result["database_after_bytes"] = db_path.stat().st_size
                    result["after_load"] = sample(process)
                    time.sleep(5)
                    result["after_rest"] = sample(process)
                    descendants = process.children(recursive=True)
                    _, result["normal_close_ms"] = measure(lambda: (request_close(host.pid), host.wait(timeout=15)))
                    _, remaining = psutil.wait_procs(descendants, timeout=10)
                    assert not remaining
                    result["owned_processes_remaining"] = len(remaining)
                    data["large_library"][count] = result
                    save("workspace-performance.json", data)
                print(f"library {count}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("database", "installed", "seed"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("count", nargs="?", type=int)
    args = parser.parse_args()
    if args.mode == "seed":
        seed(Path(args.path), args.count)
    else:
        {"database": database, "installed": installed}[args.mode]()
