"""Verify a normal close while the installed release sidecar is still ready."""
import ctypes
import hashlib
import json
import os
import socket
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

import psutil
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get('AI_NOTES_WORKSPACE_EVIDENCE', ROOT / 'artifacts/v01-04'))
EVIDENCE = OUT / 'ready-shutdown-evidence.json'
MANIFEST = OUT / 'build-manifest.json'
APP = Path(os.environ.get('AI_NOTES_DESKTOP_EXE', OUT / 'install-release/ai-notes.exe'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def request_close(pid):
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    windows = []

    @callback_type
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, len(title))
        if owner.value == pid and user32.IsWindowVisible(hwnd) and title.value == "AI Notes":
            windows.append(hwnd)
        return True

    assert user32.EnumWindows(visit, 0)
    assert len(windows) == 1
    assert user32.PostMessageW(windows[0], 0x0010, 0, 0)


def test_close_when_ready_gracefully_stops_sidecar(tmp_path):
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    sidecar_exe = APP.parent / 'sidecar/ai-notes-sidecar.exe'
    assert digest(APP) == manifest['installed_host']['sha256']
    assert digest(sidecar_exe) == manifest['installed_sidecar']['sha256']
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        cdp_port = sock.getsockname()[1]
    env = dict(os.environ, AI_NOTES_DATA_DIRECTORY=str(tmp_path / '隔离 数据'))
    env['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = f'--remote-debugging-address=127.0.0.1 --remote-debugging-port={cdp_port}'
    env['WEBVIEW2_USER_DATA_FOLDER'] = str(tmp_path / 'webview')
    host = subprocess.Popen([str(APP)], cwd=APP.parent, env=env)
    handle = None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = playwright.chromium.connect_over_cdp(f'http://127.0.0.1:{cdp_port}', timeout=1000)
                    break
                except Exception:
                    if host.poll() is not None or time.monotonic() >= deadline:
                        raise AssertionError('host did not start')
                    time.sleep(.1)
            page = browser.contexts[0].pages[0]
            page.context.new_cdp_session(page).send('Page.setBypassCSP', {'enabled': True})
            page.locator('.status-indicator[data-phase=ready]').wait_for(timeout=20000)
            state = page.evaluate("window.__TAURI_INTERNALS__.invoke('backend_status')")
            assert state['phase'] == 'ready' and state['pid'] and state['port']
            sidecar_pid, port = state['pid'], state['port']
            sidecar = psutil.Process(sidecar_pid)
            log_paths = [Path(entry.path) for entry in sidecar.open_files() if entry.path.endswith('diagnostics.jsonl')]
            assert len(log_paths) == 1
            log_path = log_paths[0]
            # Only read records added after this test reached Ready.
            offset = log_path.stat().st_size
            handle = kernel.OpenProcess(0x00101000, False, sidecar_pid)
            assert handle, f'OpenProcess failed: {ctypes.get_last_error()}'
            descendants = psutil.Process(host.pid).children(recursive=True)
            assert sidecar_pid in [process.pid for process in descendants]
            request_close(host.pid)
            host_exit = host.wait(timeout=15)
            assert host_exit == 0
            assert kernel.WaitForSingleObject(handle, 10000) == 0
            exit_code = wintypes.DWORD()
            assert kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            assert exit_code.value == 0, f'sidecar exit code {exit_code.value}'
            _, alive = psutil.wait_procs(descendants, timeout=10)
            assert not alive, f'owned processes remain: {[process.pid for process in alive]}'
            with socket.socket() as client:
                client.settimeout(1)
                assert client.connect_ex(('127.0.0.1', port)) != 0
            with log_path.open('rb') as stream:
                stream.seek(offset)
                records = [json.loads(line) for line in stream.read().decode('utf-8').splitlines()]
            shutdown = [row for row in records if row.get('event') == 'request' and row.get('path') == '/shutdown']
            stopped = [row for row in records if row.get('event') == 'stopped']
            assert len(shutdown) == 1 and shutdown[0].get('status') == 200
            assert len(stopped) == 1
            result = {
                'installed_host_sha256': digest(APP), 'sidecar_sha256': digest(sidecar_exe),
                'phase_before_close': state['phase'], 'host_pid': host.pid, 'sidecar_pid': sidecar_pid,
                'port': port, 'host_exit_code': host_exit, 'sidecar_exit_code': exit_code.value,
                'shutdown_request': shutdown[0], 'sidecar_stopped_event': stopped[0],
                'descendants_before_close': [process.pid for process in descendants],
                'descendants_remaining': [], 'port_open_after_close': False,
            }
            EVIDENCE.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            print(json.dumps(result, ensure_ascii=False))
    finally:
        if handle:
            kernel.CloseHandle(handle)
        if host.poll() is None:
            host.kill()
            host.wait(timeout=10)
