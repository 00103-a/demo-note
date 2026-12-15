"""Real installed directory, editor, IPC, SQLite and native exit flows."""

import json
import sqlite3
from contextlib import closing

import psutil
from playwright.sync_api import expect, sync_playwright

from test_database_install import OUT, launch
from test_ready_shutdown import request_close


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def menu(page, title, action):
    button(page, f"管理 {title}").click()
    page.get_by_role("menuitem", name=action, exact=True).click()


def rename(page, old, new):
    menu(page, old, "重命名")
    page.get_by_label("名称").fill(new)
    button(page, "确认").click()
    expect(button(page, new)).to_be_visible()


def test_installed_library_and_native_exit(tmp_path):
    profile = tmp_path / "合成目录"
    db_path = profile / "data/notes.sqlite3"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "webview") as (host, page, _, _):
            expect(page.get_by_role("heading", name="暂无笔记")).to_be_visible()
            button(page, "新建文件夹").click()
            page.get_by_label("名称").fill("学习")
            button(page, "确认").click()
            expect(button(page, "学习")).to_be_visible()
            menu(page, "学习", "新建文件夹")
            page.get_by_label("名称").fill("课程")
            button(page, "确认").click()
            expect(button(page, "课程")).to_be_visible()
            menu(page, "课程", "新建笔记")
            editor = page.get_by_role("textbox", name="笔记正文")
            expect(editor).to_be_editable()
            rename(page, "未命名笔记", "合成笔记")
            menu(page, "合成笔记", "移动")
            page.get_by_label("目标文件夹").select_option("")
            button(page, "确认").click()
            expect(page.get_by_role("navigation", name="当前笔记路径")).not_to_contain_text("课程")
            editor.fill("真实首稿")
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            with closing(sqlite3.connect(db_path)) as independent:
                content, revision, folder = independent.execute(
                    "SELECT content, revision, folder_id FROM notes"
                ).fetchone()
                assert "真实首稿" in json.dumps(json.loads(content), ensure_ascii=False)
                assert revision == 2 and folder is None
            with closing(sqlite3.connect(db_path)) as blocked:
                blocked.execute("BEGIN IMMEDIATE")
                editor.fill("保留于取消后的正文")
                request_close(host.pid)
                expect(page.get_by_role("dialog")).to_contain_text("当前笔记尚有未保存")
                button(page, "取消").click()
                assert host.poll() is None
                expect(editor).to_have_text("保留于取消后的正文")
                button(page, "关闭当前笔记").click()
                button(page, "放弃").click()
                expect(page.get_by_role("heading", name="未打开笔记")).to_be_visible()
                assert not list((profile / "recovery").glob("*.json"))
            button(page, "合成笔记").click()
            expect(editor).to_have_text("真实首稿")
            editor.fill("退出时确认保存")
            page.screenshot(path=OUT / "windows-library.png")
            request_close(host.pid)
            assert host.wait(timeout=15) == 0
        with launch(pw, profile, tmp_path / "reopen") as (_, page, _, _):
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_text("退出时确认保存")
            expect(page.locator(".editor-session")).to_contain_text("修订 3")
            menu(page, "学习", "删除")
            expect(page.get_by_role("dialog")).to_contain_text("2 个文件夹和 0 篇笔记")
            page.screenshot(path=OUT / "windows-delete-preview.png")
            button(page, "永久删除").click()
            expect(button(page, "学习")).to_have_count(0)
            expect(button(page, "合成笔记")).to_be_visible()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("删除前的未保存稿")
            menu(page, "合成笔记", "删除")
            expect(page.get_by_role("dialog")).to_contain_text("未保存的正文也将丢失")
            button(page, "取消").click()
            expect(editor).to_have_text("删除前的未保存稿")
            menu(page, "合成笔记", "删除")
            button(page, "永久删除").click()
            expect(editor).to_have_count(0)
            with closing(sqlite3.connect(db_path)) as db:
                assert db.execute("SELECT count(*) FROM notes").fetchone() == (0,)
                assert db.execute("SELECT count(*) FROM folders").fetchone() == (0,)


def test_installed_inflight_save_and_fast_switch(tmp_path):
    profile = tmp_path / "异步样本"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "webview") as (_, page, _, _):
            editor = page.get_by_role("textbox", name="笔记正文")
            for title in ("A", "B", "C"):
                button(page, "新建笔记").click()
                expect(editor).to_be_editable()
                rename(page, "未命名笔记", title)
            state = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            sidecar = psutil.Process(state["pid"])
            sidecar.suspend()
            try:
                editor.fill("写入先行草稿")
                editor.press("Control+s")
                expect(page.locator(".editor-session")).to_contain_text("保存中", timeout=1500)
                editor.fill("请求后的新输入")
                expect(button(page, "保存笔记")).to_be_disabled()
            finally:
                sidecar.resume()
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            expect(page.locator(".editor-session")).to_contain_text("未保存")
            expect(editor).to_have_text("请求后的新输入")
            with closing(sqlite3.connect(profile / "data/notes.sqlite3")) as db:
                saved = json.loads(db.execute("SELECT content FROM notes WHERE title='C'").fetchone()[0])
                assert "写入先行草稿" in json.dumps(saved, ensure_ascii=False)
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 3")
            sidecar.suspend()
            try:
                button(page, "A").click()
                expect(page.get_by_text("正在读取笔记…")).to_be_visible(timeout=1500)
                button(page, "B").click()
            finally:
                sidecar.resume()
            expect(page.get_by_role("heading", name="B", exact=True)).to_be_visible()
            expect(button(page, "B")).to_have_attribute("aria-current", "page")
