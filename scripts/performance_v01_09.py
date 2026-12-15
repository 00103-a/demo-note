"""Same installed workload before and after navigation memoization."""

import json
import os
import platform
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from uuid import uuid4

import psutil
from playwright.sync_api import expect, sync_playwright

from performance_samples import mixed_document, sample
from performance_v01_06 import measure

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ["AI_NOTES_WORKSPACE_EVIDENCE"])
sys.path.insert(0, str(ROOT / "tests/desktop"))

from test_database_install import APP, launch  # noqa: E402
from test_ready_shutdown import digest, request_close  # noqa: E402


def rpc(page, op, **data):
    return page.evaluate(
        "(operation) => window.__TAURI_INTERNALS__.invoke('workspace_request', {operation})",
        {"op": op, **data},
    )


def checkpoint(page, record):
    return page.evaluate(
        "record => window.__TAURI_INTERNALS__.invoke('recovery_put', {record})", record
    )


def seed(profile, count):
    subprocess.run(
        [str(ROOT / "backend/.venv/Scripts/python.exe"), str(ROOT / "scripts/performance_v01_07.py"),
         "seed", str(profile), str(count)], check=True,
    )


def record_counts(cdp, process):
    return {"processes": sample(process), "js": cdp.send("Runtime.getHeapUsage"),
            "dom": cdp.send("Memory.getDOMCounters")}


def main():
    data = {"host": digest(APP), "os": platform.platform(), "processor": platform.processor(),
            "ram_bytes": psutil.virtual_memory().total, "startup": [], "groups": {}}
    def write():
        (OUT / "performance-v01-09.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    with TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as folder, sync_playwright() as pw:
        root = Path(folder)
        startup = root / "startup"
        seed(startup, 100)
        for run in range(6):
            webview = root / ("webview-warm" if run >= 3 else f"webview-cold-{run}")
            with launch(pw, startup, webview) as (host, page, began, version):
                expect(page.locator(".brand")).to_be_visible()
                ui = perf_counter() - began
                expect(page.locator(".status-indicator[data-phase=ready]")).to_be_visible()
                ready = perf_counter() - began
                expect(page.get_by_role("textbox", name="笔记正文")).to_have_attribute("contenteditable", "true")
                edit = perf_counter() - began
                page.get_by_role("button", name="系统诊断", exact=True).click()
                page.get_by_role("button", name="检查连接", exact=True).click()
                page.get_by_text("连接成功，后端请求 ID：", exact=False).wait_for()
                connected = perf_counter() - began
                page.keyboard.press("Escape")
                entry = {"profile": "new-webview" if run <= 3 else "warm-webview",
                         "ui_s": ui, "ready_s": ready, "editor_s": edit, "connection_s": connected,
                         "webview": version}
                if run == 5:
                    process = psutil.Process(host.pid)
                    entry["idle_before"] = sample(process)
                    sleep(5)
                    entry["idle_after"] = sample(process)
                data["startup"].append(entry)
                write()
        for count in (100, 1000, 5000):
            profile = root / str(count)
            seed(profile, count)
            with launch(pw, profile, root / f"load-{count}") as (host, page, _, _):
                process = psutil.Process(host.pid)
                editor = page.get_by_role("textbox", name="笔记正文")
                expect(editor).to_have_attribute("contenteditable", "true")
                cdp = page.context.new_cdp_session(page)
                group = {"initial": record_counts(cdp, process), "ipc_ms": [], "refresh_ui_ms": []}
                for _ in range(8):
                    navigation, elapsed = measure(lambda: rpc(page, "navigation"))
                    assert len(navigation["notes"]) == count and "snapshot" not in navigation["notes"][0]
                    group["ipc_ms"].append(elapsed)
                refresh = page.get_by_role("button", name="刷新导航")
                for _ in range(5):
                    def refresh_ui():
                        refresh.click()
                        expect(refresh).to_be_enabled()
                    _, elapsed = measure(refresh_ui)
                    group["refresh_ui_ms"].append(elapsed)
                _, group["read_ms"] = measure(lambda: rpc(page, "read_note", id=navigation["notes"][0]["id"]))
                db = profile / "data/notes.sqlite3"
                with closing(sqlite3.connect(db)) as connection:
                    group["sqlite_projection_ms"] = [measure(lambda: (
                        connection.execute("SELECT id,parent_id,name FROM folders ORDER BY name,id").fetchall(),
                        connection.execute("SELECT id,folder_id,title FROM notes ORDER BY title,id").fetchall(),
                    ))[1] for _ in range(8)]
                if count == 5000:
                    cdp.send("HeapProfiler.startSampling", {"samplingInterval": 131072})
                    group["switch_ms"] = []
                    group["repeat"] = []
                    second = page.get_by_role("button", name="分组 001", exact=True)
                    def expand():
                        second.click()
                        expect(second).to_have_attribute("aria-expanded", "true")
                    _, group["expand_ms"] = measure(expand)
                    for round_no in range(3):
                        for index in range(1, 106):
                            item = navigation["notes"][index]
                            def change():
                                page.get_by_role("button", name=item["title"], exact=True).click()
                                expect(page.locator("main")).to_have_attribute("data-note-id", item["id"])
                                expect(editor).to_have_attribute("contenteditable", "true")
                            group["switch_ms"].append(measure(change)[1])
                        group["repeat"].append(record_counts(cdp, process))
                        print(f"finished {round_no + 1}/3 switch rounds", flush=True)
                    profile_data = cdp.send("HeapProfiler.stopSampling")
                    group["retained_sample_profile"] = profile_data
                    group["checkpoint_ms"] = []
                    group["save_ms"] = []
                    note_id = navigation["notes"][105]["id"]
                    note = rpc(page, "read_note", id=note_id)
                    current_revision = note["revision"]
                    body = mixed_document(50000)[0]
                    for index in range(1, 11):
                        session_id = str(uuid4())
                        record = {"note_id": note_id, "session_id": session_id, "sequence": 1, "generation": 1,
                                  "revision": current_revision, "version": 1,
                                  "snapshot": {"version": 1, "document": body}, "pending": None, "saved_at": 1}
                        group["checkpoint_ms"].append(measure(lambda: checkpoint(page, record))[1])
                        page.evaluate("(id) => window.__TAURI_INTERNALS__.invoke('recovery_clear', {sessionId: id, sequence: 1})", session_id)
                        body["content"][-1] = {"type": "paragraph", "content": [{"type": "text", "text": str(index)}]}
                        editor.evaluate("(el, doc) => el.editor.commands.setContent(doc, {emitUpdate: true})", body)
                        current_revision += 1
                        def save():
                            page.get_by_role("button", name="保存笔记").click()
                            expect(page.locator(".editor-session")).to_contain_text(f"修订 {current_revision}")
                            expect(page.locator(".editor-session")).to_contain_text("已保存")
                        group["save_ms"].append(measure(save)[1])
                    edit_before = sample(process)
                    edit_started = perf_counter()
                    editor.focus()
                    editor.press("Control+End")
                    group["input_ms"] = []
                    for _ in range(50):
                        elapsed = editor.evaluate("""el => new Promise(resolve => {
                          const start = performance.now();
                          el.editor.commands.insertContent("a");
                          requestAnimationFrame(() => resolve(performance.now() - start));
                        })""")
                        group["input_ms"].append(elapsed)
                    group["editing_seconds"] = perf_counter() - edit_started
                    group["editing_cpu"] = {"before": edit_before, "after": sample(process)}
                    expect(page.locator(".editor-session")).to_contain_text("已保存", timeout=10000)
                group["loaded"] = record_counts(cdp, process)
                sleep(10 if count == 5000 else 3)
                group["settled"] = record_counts(cdp, process)
                group["database_bytes"] = db.stat().st_size
                descendants = process.children(recursive=True)
                _, group["close_ms"] = measure(lambda: (request_close(host.pid), host.wait(timeout=15)))
                _, remaining = psutil.wait_procs(descendants, timeout=10)
                assert not remaining
                group["descendants_remaining"] = len(remaining)
                data["groups"][count] = group
                write()
                print(f"finished {count} notes", flush=True)


if __name__ == "__main__":
    main()
