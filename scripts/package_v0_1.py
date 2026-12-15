"""Assemble the V0.1 final review and verify every packed file."""

import json
import xml.etree.ElementTree as ET
import zipfile

from package_v01_07 import ROOT, digest, entry, sources, write

OUT = ROOT / "artifacts/v0.1-final"
BENCHMARK = ROOT / "artifacts/v0.1-baseline"
LEGACY = ROOT / "artifacts/v01-07-r1"
ARCHIVE = ROOT / "AI-NOTES-V0.1-FINAL-REVIEW.zip"
INSTALLER = OUT / "AI Notes V0.1-FINAL x64-setup.exe"
MIGRATIONS = ("0001_notes.py", "0002_folders.py")


def evidence():
    manifest = json.loads((OUT / "build-manifest.json").read_text(encoding="utf-8-sig"))
    installed = OUT / "install-release"
    assert entry(installed / "ai-notes.exe")["sha256"] == manifest["installed_host"]["sha256"]
    assert entry(installed / "sidecar/ai-notes-sidecar.exe")["sha256"] == manifest["installed_sidecar"]["sha256"]
    installation = json.loads((OUT / "install-evidence.json").read_text(encoding="utf-8-sig"))
    assert installation["installer_sha256"] == entry(INSTALLER)["sha256"]
    perf = json.loads((OUT / "performance-v01-09.json").read_text())
    assert perf["host"] == manifest["installed_host"]["sha256"]
    assert len(perf["groups"]["5000"]["switch_ms"]) == 315
    assert set(perf["groups"]) == {"100", "1000", "5000"}
    reports = {}
    for name in ("backend", "browser", "desktop", "frozen", "frontend"):
        report = ET.parse(OUT / f"{name}.xml").getroot()
        suites = [report] if report.tag == "testsuite" else report.findall("testsuite")
        passed = sum(int(suite.attrib["tests"]) for suite in suites)
        assert passed and all(
            int(suite.get(key, "0")) == 0
            for suite in suites for key in ("failures", "errors", "skipped", "disabled")
        ), name
        reports[name] = passed
    write(OUT / "test-totals.json", reports)


def package():
    evidence()
    files = sources()
    for name in (
        "LEARNING_GUIDE.md", "USER_GUIDE.md", "ACCEPTANCE_CHECKLIST.md",
        "scripts/package_v0_1.py", "scripts/package_v01_07_r1.py",
        "scripts/performance_v01_09.py", "scripts/navigation_layers_v01_09.py",
    ):
        files[name] = ROOT / name
    r1 = json.loads((LEGACY / "source-hashes.json").read_text())
    current = {name: entry(path) for name, path in files.items()}
    for migration in MIGRATIONS:
        name = f"backend/migrations/versions/{migration}"
        assert current[name] == r1[name]
    write(OUT / "source-hashes.json", current)
    write(OUT / "changes-v01-07-r1.json", {
        "added": sorted(set(current) - set(r1)),
        "modified": sorted(name for name in current.keys() & r1.keys() if current[name] != r1[name]),
        "removed": sorted(set(r1) - set(current)),
    })
    for directory in (OUT, BENCHMARK):
        for path in directory.iterdir():
            if path.is_file() and (
                path.suffix in {".json", ".xml", ".log", ".md", ".png"} or path == INSTALLER
            ) and path.name not in {"archive-manifest.json", "review-sha256.json"}:
                files[path.relative_to(ROOT).as_posix()] = path
    legacy_installer = LEGACY / "AI Notes V01-07-R1 x64-setup.exe"
    files[legacy_installer.relative_to(ROOT).as_posix()] = legacy_installer
    hashes = {name: entry(path) for name, path in sorted(files.items())}
    manifest_file = OUT / "archive-manifest.json"
    write(manifest_file, hashes)
    temporary = ARCHIVE.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, name)
        archive.write(manifest_file, "archive-manifest.json")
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
