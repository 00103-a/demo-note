"""Verify and assemble the FINAL-R1 review without changing FINAL evidence."""

import difflib
import json
import xml.etree.ElementTree as ET
import zipfile

from package_v01_07 import ROOT, digest, entry, write

OUT = ROOT / "artifacts/v0.1-final-r1"
BASE = ROOT / "artifacts/v0.1-final"
ARCHIVE = ROOT / "AI-NOTES-V0.1-FINAL-R1-REVIEW.zip"
ORIGINAL = ROOT / "AI-NOTES-V0.1-FINAL-REVIEW.zip"
INSTALLER = OUT / "AI Notes V0.1-FINAL-R1 x64-setup.exe"
EXPECTED = {"backend": 63, "frontend": 41, "browser": 25, "desktop": 15, "frozen": 9, "after": 3}


def junit(path):
    report = ET.parse(path).getroot()
    suites = [report] if report.tag == "testsuite" else report.findall("testsuite")
    return {
        key: sum(int(suite.get(key, "0")) for suite in suites)
        for key in ("tests", "failures", "errors", "skipped")
    }


def verify_runs():
    stats = {}
    for key, count in EXPECTED.items():
        path = "browser-native.xml" if key == "browser" else f"{key}.xml"
        actual = junit(OUT / path)
        assert actual == {"tests": count, "failures": 0, "errors": 0, "skipped": 0}, (key, actual)
        stats[key] = actual
    stats["before"] = junit(OUT / "before.xml")
    assert stats["before"] == {"tests": 3, "failures": 2, "errors": 0, "skipped": 0}
    assert "2 passed; 0 failed" in (OUT / "rust.log").read_text(encoding="utf-8")
    build = json.loads((OUT / "build-manifest.json").read_text(encoding="utf-8-sig"))
    installed = OUT / "install-release"
    assert entry(installed / "ai-notes.exe")["sha256"] == build["installed_host"]["sha256"]
    assert entry(installed / "sidecar/ai-notes-sidecar.exe")["sha256"] == build["installed_sidecar"]["sha256"]
    shutdown = json.loads((OUT / "ready-shutdown-evidence.json").read_text())
    assert shutdown["installed_host_sha256"] == build["installed_host"]["sha256"]
    with (OUT / "install-evidence.json").open(encoding="utf-8-sig") as stream:
        installation = json.load(stream)
    assert installation["exit_code"] == 0 and installation["registration_restored"]
    assert installation["installer_sha256"] == entry(INSTALLER)["sha256"]
    write(OUT / "test-totals.json", stats)


def package():
    verify_runs()
    previous = json.loads((BASE / "review-sha256.json").read_text())
    assert entry(ORIGINAL) == previous["archive"]
    baseline = json.loads((BASE / "source-hashes.json").read_text())
    added = (
        "scripts/package_v0_1_r1.py", "src/workspace/autosave-recovery.test.ts",
        "tests/browser/test_autosave_recovery_actions.py",
    )
    files = {name: ROOT / name for name in (*baseline, *added)}
    current = {name: entry(path) for name, path in files.items()}
    changed = sorted(name for name in baseline if current[name] != baseline[name])
    assert {name for name in changed if name.startswith(("src/", "src-tauri/", "backend/"))} == {
        "src/workspace/edit-session.ts", "src/workspace/recovery.ts", "src/workspace/Library.tsx",
    }
    write(OUT / "source-hashes.json", current)
    write(OUT / "changes-final.json", {"baseline": previous["archive"], "added": list(added), "modified": changed})
    differences = []
    with zipfile.ZipFile(ORIGINAL) as previous_zip:
        for name in sorted([*changed, *added]):
            original = previous_zip.read(name).decode("utf-8-sig").splitlines(keepends=True) if name in baseline else []
            modified = files[name].read_text(encoding="utf-8-sig").splitlines(keepends=True)
            original = [line.replace("\r\n", "\n") for line in original]
            differences.extend(difflib.unified_diff(
                original, modified, fromfile=f"FINAL/{name}" if original else "/dev/null",
                tofile=f"FINAL-R1/{name}",
            ))
    (OUT / "FINAL-to-R1.patch").write_text("".join(differences), encoding="utf-8")
    for path in OUT.iterdir():
        if path.is_file() and (
            path == INSTALLER or path.suffix in {".json", ".xml", ".log", ".md", ".png", ".patch"}
        ) and path.name not in {"archive-manifest.json", "review-sha256.json"}:
            files[path.relative_to(ROOT).as_posix()] = path
    for stage, names in (
        ("v0.1-final", ("performance-v01-09.json", "V01-09-REVIEW.md", "navigation-layers.json", "V01-08-POC-04.md", "V01-10-REVIEW.md")),
        ("v0.1-baseline", ("performance-v01-09.json",)),
        ("v01-07-r1", ("AI Notes V01-07-R1 x64-setup.exe",)),
    ):
        for name in names:
            key = f"artifacts/{stage}/{name}"
            files[key] = ROOT / key
    hashes = {name: entry(path) for name, path in sorted(files.items())}
    manifest = OUT / "archive-manifest.json"
    write(manifest, hashes)
    temporary = ARCHIVE.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, name)
        archive.write(manifest, "archive-manifest.json")
    with zipfile.ZipFile(temporary) as archive:
        assert archive.testzip() is None
        assert len(archive.namelist()) == len(hashes) + 1 == len(set(archive.namelist()))
        for name, expected in hashes.items():
            data = archive.read(name)
            assert len(data) == expected["bytes"] and digest(data) == expected["sha256"], name
        assert not any(name.endswith((".db", ".sqlite3", ".env")) for name in archive.namelist())
    temporary.replace(ARCHIVE)
    result = {"archive": entry(ARCHIVE), "installer": entry(INSTALLER), "verified_files": len(hashes)}
    write(OUT / "review-sha256.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    package()
