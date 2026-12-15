import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil
from playwright.sync_api import sync_playwright
from library_fixture import seed_workspace

APP = Path(os.environ.get('AI_NOTES_DESKTOP_EXE', Path(__file__).resolve().parents[2] / 'src-tauri/target/release/ai-notes.exe'))
EVIDENCE = Path(os.environ.get('AI_NOTES_WORKSPACE_EVIDENCE', Path(__file__).resolve().parents[2] / 'artifacts/v01-04'))


def test_desktop_check_crash_reload_and_exit(tmp_path):
    seed_workspace(tmp_path / '隔离 数据')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        cdp = sock.getsockname()[1]
    env = dict(os.environ, AI_NOTES_DATA_DIRECTORY=str(tmp_path / '隔离 数据'))
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = f'--remote-debugging-address=127.0.0.1 --remote-debugging-port={cdp}'
    env['WEBVIEW2_USER_DATA_FOLDER'] = str(tmp_path / 'webview')
    process = subprocess.Popen([str(APP)], cwd=APP.parent, env=env)
    browser = None
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                try:
                    browser = playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{cdp}', timeout=1000)
                    break
                except Exception:
                    if process.poll() is not None:
                        raise AssertionError(f'host exited: {process.returncode}')
                    time.sleep(.2)
            assert browser is not None, 'WebView2 debugging endpoint unavailable'
            page = browser.contexts[0].pages[0]
            page.context.new_cdp_session(page).send('Page.setBypassCSP', {'enabled': True})
            page.wait_for_function("document.querySelector('.status-indicator')?.dataset.phase === 'ready'", timeout=25000)
            state = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            assert state['phase'] == 'ready'
            sidecar_pid, port = state['pid'], state['port']
            command_line = ' '.join(psutil.Process(sidecar_pid).cmdline()).lower()
            assert 'bearer ' not in command_line and '--token' not in command_line
            storage = page.evaluate("({local: {...localStorage}, session: {...sessionStorage}, cookie: document.cookie})")
            assert not storage['local'] and not storage['session'] and not storage['cookie']
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/health', timeout=2)
                raise AssertionError('unauthenticated request unexpectedly succeeded')
            except urllib.error.HTTPError as error:
                assert error.code == 401
            page.get_by_role('button', name='系统诊断', exact=True).click()
            page.get_by_role('button', name='检查连接').click()
            page.get_by_text('连接成功，后端请求 ID：', exact=False).wait_for(timeout=10000)
            identifier = page.get_by_role('dialog').locator('code').inner_text()
            page.keyboard.press('Escape')
            page.get_by_role('dialog').wait_for(state='hidden')
            assert len(identifier) == 36 and not identifier.startswith('mock-')
            # Observe the FastAPI-owned file, not a frontend or Rust cache.
            log_paths = [Path(item.path) for item in psutil.Process(sidecar_pid).open_files()
                         if item.path.endswith('diagnostics.jsonl')]
            assert len(log_paths) == 1, 'FastAPI diagnostic file not found'
            rows = [json.loads(line) for line in log_paths[0].read_text(encoding='utf-8').splitlines()]
            matching = [row for row in rows if row.get('request_id') == identifier]
            assert len(matching) == 1 and matching[0]['path'] == '/health' and matching[0]['status'] == 200
            assert 'authorization' not in matching[0] and 'token' not in matching[0]
            listener_counts = []
            for _ in range(6):
                page.reload()
                page.wait_for_function("document.querySelector('.status-indicator')?.dataset.phase === 'ready'", timeout=15000)
                count = page.evaluate("Object.getOwnPropertyNames((window.__internal_unstable_listeners_object_id__ || {})['backend-status'] || {}).length")
                listener_counts.append(count)
            assert listener_counts == [1] * 6, f'JS listener counts: {listener_counts}'
            editor = page.get_by_role('textbox', name='笔记正文')
            if os.environ.get('AI_NOTES_EXPECT_EDITOR') == '1':
                editor.wait_for()
            if editor.count():
                editor.press('Control+End')
                page.keyboard.press('Enter')
                page.keyboard.insert_text('安装版恢复探针')
                editor.evaluate("e => window.originalEditor = e.editor")
                document = editor.evaluate("e => e.editor.getJSON()")
                assert '安装版恢复探针' in editor.inner_text()
            else:
                document = None
            psutil.Process(sidecar_pid).kill()
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                current = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
                if current["phase"] == "ready" and current["generation"] >= 2:
                    break
                time.sleep(.1)
            else:
                raise AssertionError(f"backend did not restart: {current}")
            page.wait_for_function("document.querySelector('.status-indicator')?.dataset.phase === 'ready'", timeout=15000)
            if document is not None:
                page.wait_for_function("window.originalEditor?.view.dom.isContentEditable")
                assert editor.evaluate("e => e.editor === window.originalEditor && e.isContentEditable")
                assert editor.evaluate("e => e.editor.getJSON()") == document
            page.get_by_role('button', name='系统诊断', exact=True).click()
            page.get_by_role('button', name='检查连接').click()
            try:
                page.get_by_text('连接成功，后端请求 ID：', exact=False).wait_for(timeout=10000)
            except Exception:
                print('UI:', page.locator('body').inner_text())
                print('STATUS:', page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')"))
                raise
            assert page.get_by_role('dialog').locator('code').inner_text() != identifier
            restarted = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            assert restarted['pid'] != sidecar_pid
            evidence = {'first_pid': sidecar_pid, 'first_port': port, 'first_request_id': identifier, 'diagnostic_match': matching[0], 'restarted_pid': restarted['pid'], 'restarted_request_id': page.get_by_role('dialog').locator('code').inner_text()}
            evidence['webview_listener_counts'] = listener_counts
            (EVIDENCE / 'desktop-request-evidence.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
            print(json.dumps(evidence))
            page.keyboard.press('Escape')
            page.get_by_role('dialog').wait_for(state='hidden')
            # A suspended real sidecar forces the normal IPC/HTTP timeout path.
            paused = psutil.Process(restarted['pid'])
            paused.suspend()
            try:
                timeout_error = page.evaluate("window.__TAURI_INTERNALS__.invoke('check_connection').then(() => ({code: 'unexpected_success'}), e => e)")
                assert timeout_error['code'] == 'timeout' and timeout_error['http_status'] is None
            finally:
                paused.resume()
            evidence['ipc_timeout'] = timeout_error
            # Exhaust the fixed restart budget using real process termination, no fault endpoint.
            psutil.Process(restarted['pid']).kill()
            deadline = time.monotonic() + 10
            unavailable = None
            page.locator('.status-indicator[data-phase=recovering]').wait_for(timeout=10000)
            while time.monotonic() < deadline:
                phase = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
                if phase['phase'] == 'recovering':
                    unavailable = page.evaluate("window.__TAURI_INTERNALS__.invoke('check_connection').then(() => ({code: 'unexpected_success'}), e => e)")
                    break
                time.sleep(.02)
            assert unavailable and unavailable['code'] == 'backend_unavailable'
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                third = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
                if third['phase'] == 'ready' and third['generation'] == 3:
                    break
                time.sleep(.05)
            assert third['phase'] == 'ready' and third['generation'] == 3
            psutil.Process(third['pid']).kill()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                final = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
                if final['phase'] == 'failed':
                    break
                time.sleep(.05)
            assert final['phase'] == 'failed' and process.poll() is None
            page.locator('.status-indicator[data-phase=failed]').wait_for()
            if document is not None:
                assert editor.get_attribute('contenteditable') == 'false'
                assert editor.evaluate("e => e.editor.getJSON()") == document
                page.screenshot(path=EVIDENCE / 'windows-backend-failed.png')
            assert page.get_by_role('button', name='间隔复习', exact=True).is_disabled()
            page.get_by_role('button', name='折叠侧栏').click()
            page.get_by_role('button', name='展开侧栏').click()
            if document is not None:
                assert editor.get_attribute('contenteditable') == 'false'
                assert page.get_by_role('heading', name='主动回忆', exact=True).is_visible()
                editor.wait_for()
                assert editor.evaluate("e => e.editor.getJSON()") == document
                evidence['editor_document_preserved'] = True
            refused = page.evaluate("window.__TAURI_INTERNALS__.invoke('check_connection').then(() => ({code: 'unexpected_success'}), e => e)")
            assert refused['code'] == 'backend_unavailable'
            evidence.update({'during_recovery': unavailable, 'exhausted': final['phase'], 'after_exhaustion': refused, 'third_pid': third['pid']})
            (EVIDENCE / 'desktop-request-evidence.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
            # Native close asks the Rust supervisor to shut the sidecar down.
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            windows = []
            @callback_type
            def visit(hwnd, _):
                owner = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value == process.pid and user32.IsWindowVisible(hwnd):
                    windows.append(hwnd)
                return True
            user32.EnumWindows(visit, 0)
            assert windows
            descendants = psutil.Process(process.pid).children(recursive=True)
            user32.PostMessageW(windows[0], 0x0010, 0, 0)
            if document is not None:
                page.get_by_role('button', name='放弃', exact=True).click()
            assert process.wait(timeout=15) == 0
            assert not psutil.pid_exists(third['pid'])
            _, alive = psutil.wait_procs(descendants, timeout=10)
            assert not alive, f'owned processes remain: {[p.pid for p in alive]}'
            for closed_port in (port, restarted['port'], third['port']):
                with socket.socket() as client:
                    client.settimeout(1)
                    assert client.connect_ex(('127.0.0.1', closed_port)) != 0
            evidence['closed_ports'] = [port, restarted['port'], third['port']]
            evidence['descendants_remaining'] = []
            (EVIDENCE / 'desktop-request-evidence.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def test_hard_host_exit_cleans_owned_processes(tmp_path):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        cdp = sock.getsockname()[1]
    env = dict(os.environ, AI_NOTES_DATA_DIRECTORY=str(tmp_path / '隔离 数据'))
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = f'--remote-debugging-address=127.0.0.1 --remote-debugging-port={cdp}'
    env['WEBVIEW2_USER_DATA_FOLDER'] = str(tmp_path / 'webview')
    process = subprocess.Popen([str(APP)], cwd=APP.parent, env=env)
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{cdp}', timeout=1000)
                    break
                except Exception:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise AssertionError('host did not start')
                    time.sleep(.1)
            page = browser.contexts[0].pages[0]
            page.context.new_cdp_session(page).send('Page.setBypassCSP', {'enabled': True})
            page.locator('.status-indicator[data-phase=ready]').wait_for(timeout=20000)
            state = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            descendants = psutil.Process(process.pid).children(recursive=True)
            assert state['pid'] in [p.pid for p in descendants]
            process.kill()
            process.wait(timeout=10)
            _, alive = psutil.wait_procs(descendants, timeout=12)
            assert not alive, f'owned process survivors: {[p.pid for p in alive]}'
            with socket.socket() as client:
                client.settimeout(1)
                assert client.connect_ex(('127.0.0.1', state['port'])) != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
