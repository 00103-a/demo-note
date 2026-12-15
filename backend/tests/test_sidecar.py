import json
import os
import queue
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "sidecar.py"
TOKEN = "a" * 32


def request(port: int, token: str | None, path: str = "/health", method: str = "GET"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=2) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def read_bootstrap(process: subprocess.Popen, seconds: float = 10) -> int:
    assert process.stdout is not None
    lines: queue.Queue[str] = queue.Queue(maxsize=1)
    reader = threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
    reader.start()
    try:
        return json.loads(lines.get(timeout=seconds))["port"]
    except queue.Empty as error:
        process.kill()
        process.wait(timeout=5)
        raise AssertionError("backend bootstrap timed out") from error


@pytest.fixture
def running(tmp_path):
    executable = os.environ.get("AI_NOTES_SIDECAR_EXE")
    command = [executable] if executable else [sys.executable, str(SCRIPT)]
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert process.stdin and process.stdout
        process.stdin.write(
            json.dumps({"token": TOKEN, "data_directory": str(tmp_path / "临时 数据")}) + "\n"
        )
        process.stdin.close()
        port = read_bootstrap(process)
        for _ in range(100):
            try:
                if request(port, TOKEN)[0] == 200:
                    break
            except OSError, urllib.error.URLError:
                time.sleep(0.05)
        else:
            pytest.fail("backend not ready")
        yield process, port
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_authenticated_health_has_distinct_request_ids(running):
    _, port = running
    first = request(port, TOKEN)[1]
    second = request(port, TOKEN)[1]
    assert first["ready"] is True
    assert first["request_id"] != second["request_id"]


def test_missing_and_wrong_tokens_are_rejected(running):
    _, port = running
    for token in (None, "incorrect", "b" * 32):
        assert request(port, token) == (401, {"code": "authentication_required"})


def test_test_fault_route_is_absent(running):
    _, port = running
    assert request(port, TOKEN, "/test/fault", "POST")[0] == 404


def test_shutdown_exits_and_releases_port(running):
    process, port = running
    assert request(port, TOKEN, "/shutdown", "POST") == (200, {"requested": True})
    assert process.wait(timeout=5) == 0
    with socket.socket() as client:
        assert client.connect_ex(("127.0.0.1", port)) != 0


def test_old_token_is_rejected_by_new_session(running, tmp_path):
    first, _ = running
    fresh_token = "b" * 32
    executable = os.environ.get("AI_NOTES_SIDECAR_EXE")
    command = [executable] if executable else [sys.executable, str(SCRIPT)]
    second = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    assert second.stdin and second.stdout
    try:
        second.stdin.write(
            json.dumps({"token": fresh_token, "data_directory": str(tmp_path / "second")}) + "\n"
        )
        second.stdin.close()
        port = read_bootstrap(second)
        for _ in range(100):
            try:
                if request(port, fresh_token)[0] == 200:
                    break
            except OSError, urllib.error.URLError:
                time.sleep(0.05)
        else:
            pytest.fail("second backend not ready")
        assert first.poll() is None
        assert request(port, TOKEN) == (401, {"code": "authentication_required"})
        assert request(port, fresh_token)[0] == 200
        assert request(port, fresh_token, "/shutdown", "POST")[0] == 200
        assert second.wait(timeout=5) == 0
    finally:
        if second.poll() is None:
            second.kill()
            second.wait(timeout=5)


def test_diagnostic_log_matches_response_and_never_contains_credentials(tmp_path):
    token = "sensitive_test_token_" + "x" * 32
    log = tmp_path / "diagnostics.jsonl"
    executable = os.environ.get("AI_NOTES_SIDECAR_EXE")
    command = [executable] if executable else [sys.executable, str(SCRIPT)]
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert process.stdin and process.stdout
        process.stdin.write(json.dumps({"token": token, "data_directory": str(tmp_path)}) + "\n")
        process.stdin.close()
        port = read_bootstrap(process)
        for _ in range(100):
            try:
                code, response = request(port, token)
                if code == 200:
                    break
            except OSError, urllib.error.URLError:
                time.sleep(0.05)
        assert code == 200
        request(port, "bad_secret_credential")
        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert any(
            row.get("request_id") == response["request_id"]
            and row.get("status") == 200
            and row.get("path") == "/health"
            and row.get("elapsed_ms") >= 0
            for row in records
        )
        text = log.read_text(encoding="utf-8")
        assert token not in text and "bad_secret_credential" not in text and "Bearer" not in text
        assert request(port, token, "/shutdown", "POST")[0] == 200
        assert process.wait(timeout=5) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


@pytest.mark.parametrize("failure", ["corrupt", "future"])
def test_invalid_database_sidecar_never_announces_port(tmp_path, failure):
    data = tmp_path / "data"
    data.mkdir()
    db = data / "notes.sqlite3"
    if failure == "corrupt":
        db.write_bytes(b"not a SQLite database")
        expected = "database_unavailable"
    else:
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute("CREATE TABLE alembic_version(version_num TEXT)")
            connection.execute("INSERT INTO alembic_version VALUES ('future')")
        expected = "database_version_unsupported"
    before = db.read_bytes()
    executable = os.environ.get("AI_NOTES_SIDECAR_EXE")
    command = [executable] if executable else [sys.executable, str(SCRIPT)]
    result = subprocess.run(
        command,
        check=False,
        input=json.dumps({"token": TOKEN, "data_directory": str(tmp_path)}) + "\n",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1 and json.loads(result.stdout) == {"code": expected}
    assert db.read_bytes() == before
    records = (tmp_path / "diagnostics.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(item)["event"] for item in records] == ["starting", "startup_failed"]
