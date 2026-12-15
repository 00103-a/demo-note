import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def vite():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = ROOT / os.environ.get("AI_NOTES_VITE_LOG", "artifacts/v01-04/vite.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as stream:
        proc = subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", str(port), "--strictPort", "--bypass-lock"], cwd=ROOT, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"Vite exited {proc.returncode}; see {log}")
                try:
                    with opener.open(url, timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                pytest.fail(f"Vite did not become ready; see {log}")
            yield url, proc
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


@pytest.mark.parametrize('mode, expected', [('', '连接成功'), ('failure', 'backend_unavailable'), ('delay', 'timeout')])
def test_development_mock(vite, mode, expected):
    url, server_process = vite
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("AI_NOTES_BROWSER", "msedge"), headless=True, args=["--no-proxy-server", "--disable-gpu", "--disable-crash-reporter"])
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on("request", lambda req: print("REQUEST", req.url))
            page.on("response", lambda res: print("RESPONSE", res.status, res.url))
            page.on("pageerror", lambda error: print("PAGEERROR", str(error)))
            page.on("requestfailed", lambda req: print("FAILED", req.url, req.failure))
            page.on("console", lambda msg: print("CONSOLE", msg.text))
            try:
                page.goto(url + (f"/?mock={mode}" if mode else "/"), wait_until="commit", timeout=10000)
            except Exception:
                print("VITE PROCESS:", server_process.poll())
                try:
                    print("VITE PROBE:", urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=2).status)
                except Exception as exc:
                    print("VITE PROBE ERROR:", repr(exc))
                raise
            try:
                page.get_by_text('浏览器开发模式 · Mock').wait_for()
            except Exception:
                print('BODY:', page.locator('body').inner_text(timeout=2000))
                print('VITE PROCESS:', server_process.poll())
                raise
            page.get_by_role('button', name='系统诊断').click()
            page.get_by_role('button', name='检查连接').click()
            page.get_by_text(expected, exact=False).first.wait_for()
            if not mode:
                assert page.get_by_role('dialog').locator('code').inner_text().startswith('mock-')
        finally:
            browser.close()


def test_release_without_tauri_never_uses_mock():
    import functools
    import http.server
    import threading
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / 'dist'))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='msedge', headless=True, args=['--no-proxy-server'])
            try:
                page = browser.new_page()
                page.goto(f'http://127.0.0.1:{server.server_port}/', timeout=15000)
                page.get_by_role('button', name='系统诊断').click()
                page.get_by_text('桌面运行环境不可用').wait_for(timeout=10000)
                page.get_by_role('button', name='检查连接').click()
                page.get_by_text('backend_unavailable', exact=False).wait_for(timeout=10000)
                assert page.get_by_text('Mock', exact=False).count() == 0
                assert page.get_by_text('连接成功', exact=False).count() == 0
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_react_strictmode_subscriptions_clean_up(vite):
    url, _ = vite
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='msedge', headless=True, args=['--no-proxy-server'])
        try:
            page = browser.new_page()
            page.add_init_script("""
                const interval = window.setInterval.bind(window);
                const clear = window.clearInterval.bind(window);
                window.__calibrationTest = new Set();
                window.setInterval = (handler, ms, ...args) => {
                    const id = interval(handler, ms, ...args);
                    if (ms === 30000 && new Error().stack.includes("status-controller.ts")) window.__calibrationTest.add(id);
                    return id;
                };
                window.clearInterval = (id) => { window.__calibrationTest.delete(id); clear(id); };
                window.isTauri = true;
                window.__listenerTest = { next: 0, active: new Map(), callbacks: new Map(), callbackId: 0, listen: 0, unlisten: 0 };
                window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
                window.__TAURI_INTERNALS__ = {
                    transformCallback: (fn) => {
                        const t = window.__listenerTest;
                        const id = ++t.callbackId;
                        t.callbacks.set(id, fn);
                        return id;
                    },
                    invoke: async (cmd, args) => {
                        const t = window.__listenerTest;
                        if (cmd === 'plugin:event|listen') { const id = ++t.next; t.active.set(id, { event: args.event, receive: t.callbacks.get(args.handler) }); t.listen++; return id; }
                        if (cmd === 'plugin:event|unlisten') { t.active.delete(args.eventId); t.unlisten++; return; }
                        if (cmd === 'backend_status') return { phase: 'ready', generation: 1, sequence: 1, message: '测试状态' };
                        if (cmd === 'check_connection') return { ready: true, request_id: 'test-id' };
                        if (cmd === 'workspace_request' && args.operation.op === 'navigation') return { folders: [], notes: [] };
                        throw Error('unexpected command');
                    }
                };
            """)
            page.goto(url, wait_until='domcontentloaded', timeout=15000)
            page.get_by_role('status').get_by_text('后端就绪').wait_for(timeout=10000)
            page.wait_for_function('window.__listenerTest.listen === 4 && window.__listenerTest.unlisten === 2 && window.__listenerTest.active.size === 2')
            assert page.evaluate("Array.from(window.__listenerTest.active.values(), l => l.event).sort()") == ["backend-status", "workspace-close"]
            for _ in range(8):
                trigger = page.get_by_role('button', name='系统诊断', exact=True)
                trigger.click()
                page.get_by_role('dialog').wait_for()
                expect(page.get_by_role('button', name='检查连接')).to_be_focused()
                page.keyboard.press('Escape')
                page.get_by_role('dialog').wait_for(state='hidden')
                expect(trigger).to_be_focused()
            assert page.evaluate("window.__calibrationTest.size") == 1
            assert page.evaluate("window.__listenerTest.listen") == 4
            for seq, (phase, label) in enumerate([
                ('recovering', '正在恢复'), ('failed', '后端不可用'),
                ('starting', '正在启动'), ('ready', '后端就绪'), ('stopping', '正在停止'),
            ], 2):
                page.evaluate("""([phase, seq]) => {
                    for (const listener of window.__listenerTest.active.values()) {
                        if (listener.event === 'backend-status') listener.receive({ payload: { phase, sequence: seq, generation: 1, message: phase } });
                    }
                }""", [phase, seq])
                expect(page.get_by_role('status')).to_have_text(label)
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            page.wait_for_function('window.__listenerTest.active.size === 0 && window.__listenerTest.unlisten === 4 && window.__calibrationTest.size === 0')
        finally:
            browser.close()
