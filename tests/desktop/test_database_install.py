"""Actual installed host initializes, reopens, and rejects an isolated bad database."""

import json
import os
import socket
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from test_ready_shutdown import request_close

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("AI_NOTES_WORKSPACE_EVIDENCE", ROOT / "artifacts/v01-06"))
APP = Path(os.environ.get("AI_NOTES_DESKTOP_EXE", OUT / "install-release/ai-notes.exe"))
EMPTY = json.dumps({"type": "doc", "content": [{"type": "paragraph"}]})


@contextmanager
def launch(playwright, profile, webview, *, expect_forced_exit=False, application=APP, environment=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        AI_NOTES_DATA_DIRECTORY=str(profile),
        WEBVIEW2_USER_DATA_FOLDER=str(webview),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={port}",
    )
    env.update(environment or {})
    started = time.perf_counter()
    process = subprocess.Popen([str(application)], cwd=application.parent, env=env)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                browser = playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{port}", timeout=1000,
                )
                break
            except Exception:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise
                time.sleep(.05)
        page = browser.contexts[0].pages[0]
        page.context.new_cdp_session(page).send("Page.setBypassCSP", {"enabled": True})
        page.wait_for_url("http://tauri.localhost/**", wait_until="domcontentloaded")
        yield process, page, started, browser.version
        if expect_forced_exit:
            assert process.wait(timeout=15) != 0
        elif process.poll() is None:
            request_close(process.pid)
        if not expect_forced_exit:
            assert process.wait(timeout=15) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_installed_database_lifecycle(tmp_path):
    profile = tmp_path / "中文 用户数据"
    database = profile / "data/notes.sqlite3"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "webview-1") as (_, page, _, _):
            page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=15000)
            assert database.is_file()
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0003_save_receipts",)
                assert db.execute("SELECT count(*) FROM notes").fetchone() == (0,)
        # Synthetic fixture inserted only by this isolated test, after normal exit.
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "INSERT INTO notes (id,title,content,content_schema_version,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("00000000-0000-4000-8000-000000000006", "合成安装测试", EMPTY, 1, 1,
                 "2026-12-12T00:00:00.000000Z", "2026-12-12T00:00:00.000000Z"),
            )
        previous = database.read_bytes()
        with launch(pw, profile, tmp_path / "webview-2") as (_, page, _, _):
            page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=15000)
            expect(page.get_by_role("textbox", name="笔记正文")).to_be_editable()
        assert database.read_bytes() == previous and not (profile / "backups").exists()

        bad = tmp_path / "损坏 测试"
        (bad / "data").mkdir(parents=True)
        bad_file = bad / "data/notes.sqlite3"
        original = b"synthetic invalid database"
        bad_file.write_bytes(original)
        with launch(pw, bad, tmp_path / "webview-3") as (_, page, _, _):
            page.locator(".status-indicator[data-phase=failed]").wait_for(timeout=20000)
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_count(0)
            expect(page.get_by_role("button", name="新建笔记")).to_be_disabled()
            page.get_by_role("button", name="系统诊断").click()
            expect(page.get_by_role("dialog")).to_contain_text("本地数据库不可用")
            page.screenshot(path=OUT / "windows-database-unavailable.png")
        assert bad_file.read_bytes() == original
        errors = [json.loads(line) for line in (bad / "diagnostics.jsonl").read_text().splitlines()]
        failures = [entry for entry in errors if entry["event"] == "startup_failed"]
        assert [failure["code"] for failure in failures] == ["database_unavailable"] * 3
        (OUT / "windows-database-evidence.json").write_text(json.dumps({
            "schema_revision": "0003_save_receipts", "initial_fixture_notes": 0,
            "synthetic_row_preserved": True, "profile_path_contains_spaces_and_cjk": True,
            "failed_launch_attempts": len(failures), "invalid_bytes_preserved": True,
        }, indent=2), encoding="utf-8")
