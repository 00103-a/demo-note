"""Exercise the workspace coordinator in the browser's explicit development mock."""

from playwright.sync_api import expect, sync_playwright

from test_browser import vite  # noqa: F401


def test_composition_defers_save_and_bounds_leaving(vite):  # noqa: F811
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--no-proxy-server"])
        try:
            page = browser.new_page()
            page.goto(vite[0], wait_until="domcontentloaded")
            page.get_by_role("button", name="新建笔记", exact=True).click()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("已有编辑")
            editor.dispatch_event("compositionstart", {"data": "ni"})
            page.keyboard.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("保存中")
            editor.dispatch_event("compositionend", {"data": "你"})
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            editor.fill("结束组合后仍应保留")
            editor.dispatch_event("compositionstart", {"data": "ni"})
            page.get_by_role("button", name="关闭当前笔记", exact=True).click()
            expect(page.get_by_role("alert")).to_contain_text("输入法尚未完成", timeout=4000)
            expect(editor).to_have_text("结束组合后仍应保留")
            expect(page.locator(".editor-session")).to_contain_text("未保存")
            editor.dispatch_event("compositionend", {"data": "你"})
        finally:
            browser.close()
