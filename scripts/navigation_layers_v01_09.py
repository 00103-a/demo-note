"""Complement the installed IPC test with source-side service/JSON/HTTP timings."""

import json
import os
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from performance_v01_07 import ROOT, seed

sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend/tests"))

from database.engine import open_database  # noqa: E402
from notes.api import Navigation  # noqa: E402
from notes.service import NoteService  # noqa: E402
from test_sidecar import read_bootstrap  # noqa: E402


def ms(start):
    return (perf_counter() - start) * 1000


def collect(profile, count):
    seed(profile, count)
    results = {"service_ms": [], "schema_ms": [], "json_ms": [], "http_ms": []}
    with open_database(profile) as sessions:
        notes = NoteService(sessions)
        for _ in range(8):
            started = perf_counter()
            navigation = notes.navigation()
            results["service_ms"].append(ms(started))
            started = perf_counter()
            model = Navigation.model_validate(navigation)
            results["schema_ms"].append(ms(started))
            started = perf_counter()
            data = model.model_dump_json()
            results["json_ms"].append(ms(started))
            assert len(model.notes) == count and data
    token = uuid4().hex
    with subprocess.Popen(
        [sys.executable, "sidecar.py"], cwd=ROOT / "backend",
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            child.stdin.write(json.dumps({"token": token, "data_directory": str(profile)}) + "\n")
            child.stdin.close()
            port = read_bootstrap(child)
            with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as connection:
                headers = {"Authorization": f"Bearer {token}"}
                for _ in range(8):
                    started = perf_counter()
                    connection.request("GET", "/api/navigation", headers=headers)
                    response = connection.getresponse()
                    body = response.read()
                    results["http_ms"].append(ms(started))
                    assert response.status == 200 and len(json.loads(body)["notes"]) == count
                    results["http_bytes"] = len(body)
                connection.request("POST", "/shutdown", headers=headers)
                assert connection.getresponse().status == 200
            assert child.wait(timeout=5) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
    return results


if __name__ == "__main__":
    output = Path(os.environ["AI_NOTES_WORKSPACE_EVIDENCE"])
    with TemporaryDirectory(dir=output, ignore_cleanup_errors=True) as temp:
        data = {str(n): collect(Path(temp) / str(n), n) for n in (100, 1000, 5000)}
    (output / "navigation-layers.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
