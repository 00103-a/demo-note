"""Exercise the installed workspace using its native window and WebView."""
import ctypes
import json
import os
import socket
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from test_ready_shutdown import request_close
from library_fixture import seed_workspace

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("AI_NOTES_WORKSPACE_EVIDENCE", ROOT / "artifacts/v01-04"))
APP = Path(os.environ.get("AI_NOTES_DESKTOP_EXE", OUT / "install-release/ai-notes.exe"))


def resize_window(pid, width, height):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    windows = []

    @callback_type
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        user32.GetWindowTextW(hwnd, title, len(title))
        if owner.value == pid and title.value == "AI Notes":
            windows.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    assert len(windows) == 1
    hwnd = windows[0]
    outer, client = wintypes.RECT(), wintypes.RECT()
    assert user32.GetWindowRect(hwnd, ctypes.byref(outer))
    assert user32.GetClientRect(hwnd, ctypes.byref(client))

    class MinMaxInfo(ctypes.Structure):
        _fields_ = [(name, wintypes.POINT) for name in (
            "reserved", "max_size", "max_position", "min_track_size", "max_track_size"
        )]

    tracking = MinMaxInfo()
    user32.SendMessageW(hwnd, 0x0024, 0, ctypes.addressof(tracking))
    frame_width = outer.right - outer.left - client.right
    frame_height = outer.bottom - outer.top - client.bottom
    assert user32.SetWindowPos(hwnd, None, 0, 0, width + frame_width, height + frame_height, 0x0006)
    return [tracking.min_track_size.x, tracking.min_track_size.y]


def screenshot(page, name):
    page.screenshot(path=OUT / f"{name}.png")


def assert_layout(page):
    return page.evaluate("""() => {
      const toolbar = document.querySelector('.workspace-toolbar').getBoundingClientRect();
      const work = document.querySelector('main').getBoundingClientRect();
      const footer = document.querySelector('footer').getBoundingClientRect();
      return {
        width: innerWidth, height: innerHeight,
        aligned: Math.abs(toolbar.bottom - work.top) <= 1 && Math.abs(work.bottom - footer.top) <= 1 &&
          work.right <= innerWidth + 1 && footer.bottom <= innerHeight + 1 &&
          document.documentElement.scrollWidth === innerWidth &&
          document.querySelector('main').scrollWidth === document.querySelector('main').clientWidth
      };
    }""")


def test_installed_workspace(tmp_path):
    seed_workspace(tmp_path / "隔离 数据")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, AI_NOTES_DATA_DIRECTORY=str(tmp_path / "隔离 数据"),
               WEBVIEW2_USER_DATA_FOLDER=str(tmp_path / "webview"),
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={port}")
    host = subprocess.Popen([str(APP)], cwd=APP.parent, env=env)
    errors = []
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=1000)
                    break
                except Exception:
                    if host.poll() is not None or time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            page = browser.contexts[0].pages[0]
            page.context.new_cdp_session(page).send("Page.setBypassCSP", {"enabled": True})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=20000)
            expect(page.get_by_role("heading", name="主动回忆", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="主动回忆", exact=True)).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("main").get_by_text("已保存", exact=True)).to_be_visible()
            assert page.locator("article ol li").count() == 3
            assert "问题：" in page.locator("article pre").inner_text()
            initial = assert_layout(page)
            assert initial == {"width": 1200, "height": 800, "aligned": True}
            screenshot(page, "default")
            tracking = resize_window(host.pid, 800, 600)
            assert tracking[0] >= 800 and tracking[1] >= 600
            page.wait_for_function("innerWidth >= 798 && innerWidth <= 804 && innerHeight >= 598 && innerHeight <= 604", timeout=5000)
            small = assert_layout(page)
            assert small["aligned"]
            screenshot(page, "minimum")
            resize_window(host.pid, 1030, 705)
            page.wait_for_function("innerWidth > 810 && innerWidth < 1190", timeout=5000)
            intermediate = assert_layout(page)
            assert intermediate["aligned"]

            separator = page.get_by_role("separator", name="调整侧栏宽度")
            box = separator.bounding_box()
            assert box
            for destination, expected_width in [(490, "320"), (40, "180")]:
                box = separator.bounding_box()
                assert box
                page.mouse.move(box["x"] + box["width"] / 2, 150)
                page.mouse.down()
                page.mouse.move(destination, 150, steps=4)
                page.mouse.up()
                expect(separator).to_have_attribute("aria-valuenow", expected_width)
            separator.focus()
            page.keyboard.press("ArrowRight")
            expect(separator).to_have_attribute("aria-valuenow", "188")
            long_name = page.locator(".note-row").filter(has_text="复习清单：")
            assert long_name.locator(".ellipsis").evaluate("(node) => node.scrollWidth > node.clientWidth")
            folder = page.get_by_role("button", name="课程摘记", exact=True)
            folder.focus()
            page.keyboard.press("Enter")
            expect(folder).to_have_attribute("aria-expanded", "true")
            page.keyboard.press("Tab")
            expect(page.get_by_role("button", name="管理 课程摘记")).to_be_focused()
            page.keyboard.press("Tab")
            expect(page.get_by_role("button", name="信号与采样", exact=True)).to_be_focused()
            page.keyboard.press("Enter")
            expect(page.get_by_role("heading", name="信号与采样", exact=True)).to_be_visible()
            expect(page.get_by_role("navigation", name="当前笔记路径")).to_contain_text("课程摘记")
            expect(page.get_by_role("button", name="信号与采样", exact=True)).to_have_attribute("aria-current", "page")
            folder.click()
            expect(folder).to_have_attribute("aria-expanded", "false")
            expect(page.get_by_role("button", name="信号与采样", exact=True)).to_be_hidden()
            page.get_by_role("button", name="折叠侧栏").click()
            expect(page.get_by_role("navigation", name="笔记导航")).to_be_hidden()
            screenshot(page, "collapsed")
            page.get_by_role("button", name="关闭当前笔记").click()
            expect(page.get_by_role("heading", name="未打开笔记")).to_be_visible()
            expect(page.get_by_role("button", name="展开侧栏")).to_be_focused()
            screenshot(page, "empty")
            page.get_by_role("button", name="展开侧栏").click()
            expect(separator).to_have_attribute("aria-valuenow", "188")

            trigger = page.get_by_role("button", name="系统诊断", exact=True)
            trigger.focus()
            page.keyboard.press("Enter")
            dialog = page.get_by_role("dialog", name="系统诊断")
            expect(dialog.get_by_role("button", name="检查连接")).to_be_focused()
            dialog.get_by_role("button", name="检查连接").click()
            expect(dialog.get_by_text("连接成功，后端请求 ID：")).to_be_visible()
            screenshot(page, "diagnostics")
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
            assert not errors
            (OUT / "layout-evidence.json").write_text(
                json.dumps({"default": initial, "minimum": small, "resized": intermediate,
                            "native_min_track": tracking, "page_errors": errors}, indent=2), encoding="utf-8")
            request_close(host.pid)
            assert host.wait(timeout=15) == 0
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=10)
