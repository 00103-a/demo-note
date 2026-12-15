"""Fault injection against the actual installed recovery host and Sidecar."""

import json
import sqlite3
from contextlib import closing
from threading import Event
from time import monotonic
from uuid import uuid4

import psutil
from playwright.sync_api import expect, sync_playwright

from test_database_install import launch
from test_library_install import button


def wait_for_record(profile, timeout=5):
    directory = profile / "recovery"
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        for path in directory.glob("*.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if value["checkpoint"]["pending"]:
                    return path, value["checkpoint"]
            except (OSError, ValueError):
                pass
        Event().wait(.03)
    raise AssertionError("checkpoint carrying the pending request never became visible")


def test_autosaves_once_and_composition_defers_periodic_capture(tmp_path):
    profile = tmp_path / "自动保存"
    with sync_playwright() as pw, launch(pw, profile, tmp_path / "webview") as (_, page, _, _):
        button(page, "新建笔记").click()
        editor = page.get_by_role("textbox", name="笔记正文")
        editor.fill("等待组合输入结束")
        editor.dispatch_event("compositionstart", {"data": "ni"})
        editor.press("Control+s")
        expect(page.get_by_role("alert").filter(has_text="输入法尚未完成")).to_be_visible()
        page.wait_for_timeout(5300)  # Cross an actual five-second desktop timer.
        with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
            assert db.execute("SELECT revision FROM notes").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM save_receipts").fetchone() == (0,)
        assert not list((profile / "recovery").glob("*.json"))
        editor.dispatch_event("compositionend", {"data": "你"})
        expect(page.locator(".editor-session")).to_contain_text("修订 2", timeout=8000)
        expect(page.locator(".editor-session")).to_contain_text("已保存")
        page.wait_for_timeout(5300)  # Verify the following clean tick does not write.
        with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
            content, revision = db.execute("SELECT content,revision FROM notes").fetchone()
            assert revision == 2 and "等待组合输入结束" in json.dumps(json.loads(content), ensure_ascii=False)
            assert db.execute("SELECT count(*) FROM save_receipts").fetchone() == (1,)
        assert not list((profile / "recovery").glob("*.json"))


def test_host_crash_twice_before_commit_recovers_same_request(tmp_path):
    profile = tmp_path / "恢复 数据"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "initial", expect_forced_exit=True) as (host, page, _, _):
            button(page, "新建笔记").click()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("只存在恢复稿中的正文")
            state = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            sidecar = psutil.Process(state["pid"])
            sidecar.suspend()
            try:
                editor.press("Control+s")
                original_file, original = wait_for_record(profile)
                with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
                    assert db.execute("SELECT revision FROM notes").fetchone() == (1,)
                    assert db.execute("SELECT count(*) FROM save_receipts").fetchone() == (0,)
                host.kill()
                host.wait(timeout=10)
            finally:
                if host.poll() is None:
                    sidecar.resume()
                else:
                    _, survivors = psutil.wait_procs([sidecar], timeout=5)
                    assert not survivors
        with launch(pw, profile, tmp_path / "first-restart", expect_forced_exit=True) as (host, page, _, _):
            button(page, "恢复草稿").click()
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_text("只存在恢复稿中的正文")
            host.kill()
            host.wait(timeout=10)
        assert original_file.exists()
        with launch(pw, profile, tmp_path / "second-restart") as (_, page, _, _):
            button(page, "恢复草稿").click()
            editor = page.get_by_role("textbox", name="笔记正文")
            expect(editor).to_have_text("只存在恢复稿中的正文")
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            expect(page.locator(".editor-session")).to_contain_text("已保存")
            assert not original_file.exists()
            with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
                assert db.execute("SELECT id,revision FROM notes").fetchone() == (original["note_id"], 2)
                assert db.execute("SELECT id FROM save_receipts").fetchall() == [(original["pending"]["request_id"],)]


def test_corrupt_recovery_is_isolated_without_changing_database(tmp_path):
    profile = tmp_path / "损坏恢复稿"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "initial") as (_, page, _, _):
            button(page, "新建笔记").click()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("正式正文")
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
        corrupt = profile / "recovery/11111111-1111-4111-8111-111111111111.json"
        corrupt.write_text('{"sha256":"invalid"}', encoding="utf-8")
        incomplete = profile / "recovery/22222222-2222-4222-8222-222222222222.tmp"
        incomplete.write_text("not published", encoding="utf-8")
        with launch(pw, profile, tmp_path / "restart") as (_, page, _, _):
            expect(page.get_by_text("已隔离 1 份损坏恢复稿", exact=False)).to_be_visible()
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_text("正式正文")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            assert not corrupt.exists() and not incomplete.exists()
            assert len(list((profile / "recovery").glob("*.corrupt-*"))) == 1


def test_reopen_prunes_committed_and_deleted_drafts(tmp_path):
    profile = tmp_path / "已提交和已删除"
    def rpc(page, op, **data):
        return page.evaluate(
            "(operation) => window.__TAURI_INTERNALS__.invoke('workspace_request', {operation})",
            {"op": op, **data},
        )

    def publish(page, note, body):
        request_id = str(uuid4())
        attempt = {"request_id": request_id, "revision": 1, "generation": 1, "snapshot": body}
        record = {"note_id": note["id"], "session_id": str(uuid4()), "sequence": 1, "generation": 1,
                  "revision": 1, "version": 1, "snapshot": body, "pending": attempt, "saved_at": 1}
        page.evaluate(
            "record => window.__TAURI_INTERNALS__.invoke('recovery_put', {record})", record,
        )
        return request_id

    snapshot = {"version": 1, "document": {"type": "doc", "content": [{
        "type": "paragraph", "content": [{"type": "text", "text": "已提交的正文"}],
    }]}}
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "initial", expect_forced_exit=True) as (host, page, _, _):
            expect(page.locator(".status-indicator[data-phase=ready]")).to_be_visible()
            saved = rpc(page, "create_note", body={"title": "仍在库中"})
            doomed = rpc(page, "create_note", body={"title": "已删除"})
            request = publish(page, saved, snapshot)
            publish(page, doomed, snapshot)
            receipt = rpc(page, "save_note", id=saved["id"], body={
                "request_id": request, "expected_revision": 1, "snapshot": snapshot,
            })
            assert receipt["revision"] == 2 and receipt["replayed"] is False
            rpc(page, "delete_note", id=doomed["id"])
            assert len(list((profile / "recovery").glob("*.json"))) == 2
            host.kill()
            host.wait(timeout=10)
        with launch(pw, profile, tmp_path / "restart") as (_, page, _, _):
            expect(page.get_by_text("清理 1 份已删除笔记的恢复稿", exact=False)).to_be_visible()
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_text("已提交的正文")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            assert not list((profile / "recovery").glob("*.json"))
            with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
                assert db.execute("SELECT id,revision FROM notes").fetchall() == [(saved["id"], 2)]
                assert db.execute("SELECT id FROM save_receipts").fetchall() == [(request,)]
