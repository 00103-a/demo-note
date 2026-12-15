"""Test the real leave/delete UI with a deterministic failed recovery write."""

import pytest
from playwright.sync_api import expect, sync_playwright

from test_browser import vite  # noqa: F401
from test_note_read_race import BRIDGE, choose, finish, started

RECOVERY_BRIDGE = BRIDGE.replace(
    "transformCallback: () => ++handle,",
    """metadata: {},
    transformCallback: callback => {
      window.callbacks.set(++handle, callback);
      return handle;
    },""",
).replace(
    "if (command === \"plugin:event|listen\") return ++handle;",
    """if (command === "plugin:event|listen") {
      if (args.event === "workspace-close") window.closeEvent = window.callbacks.get(args.handler);
      return ++handle;
    }
    if (command === "resolve_close") { window.closeResults.push(args.allow); return; }
    if (command === "recovery_list") return {records: [], isolated: 0};
    if (command === "recovery_clear") { window.clears.push(args.sequence); return; }
    if (command === "recovery_put") throw "recovery_unwritable";""",
).replace(
    'if (op === "save_note") {',
    """if (op === "delete_note") { delete notes[id]; window.deleted.push(id); return null; }
    if (op === "save_note") {""",
)
RECOVERY_BRIDGE = """
window.callbacks = new Map();
window.closeResults = [];
window.clears = [];
window.deleted = [];
""" + RECOVERY_BRIDGE


@pytest.mark.parametrize("action", ["switch", "close", "delete"])
def test_failed_checkpoint_preserves_cancel_and_explicit_discard(vite, action):  # noqa: F811
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--no-proxy-server"])
        try:
            page = browser.new_page()
            page.add_init_script(RECOVERY_BRIDGE)
            page.goto(vite[0], wait_until="domcontentloaded")
            editor = page.get_by_role("textbox", name="笔记正文")
            expect(editor).to_have_text("原稿 A")
            editor.fill("只在编辑器里的稿件")
            choose(page, "保存笔记")
            expect(page.get_by_role("alert").filter(has_text="恢复目录无法写入")).to_be_visible()
            dialog = page.get_by_role("dialog")

            def trigger():
                if action == "switch":
                    choose(page, "B")
                elif action == "close":
                    page.evaluate("window.closeEvent({payload: 17})")
                else:
                    choose(page, "管理 A")
                    page.get_by_role("menuitem", name="删除", exact=True).click()

            trigger()
            expect(dialog).to_contain_text("未保存")
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(editor).to_have_text("只在编辑器里的稿件")
            expect(editor).to_have_attribute("contenteditable", "true")
            assert page.evaluate("window.writes") == []
            assert page.evaluate("window.deleted") == []
            if action == "close":
                page.wait_for_function("window.closeResults.length === 1")
                assert page.evaluate("window.closeResults") == [False]

            trigger()
            decision = "永久删除" if action == "delete" else "放弃"
            dialog.get_by_role("button", name=decision, exact=True).click()
            if action == "switch":
                started(page, "B")
                finish(page, 0)
                expect(editor).to_have_text("原稿 B")
            elif action == "close":
                page.wait_for_function("window.closeResults.length === 2")
                assert page.evaluate("window.closeResults") == [False, True]
            else:
                expect(page.get_by_role("button", name="A", exact=True)).to_have_count(0)
                assert page.evaluate("window.deleted") == ["A"]
            assert page.evaluate("window.writes") == []
            assert len(page.evaluate("window.clears")) == 1
        finally:
            browser.close()
