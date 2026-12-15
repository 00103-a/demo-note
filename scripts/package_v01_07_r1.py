"""Package V01-07-R1 and verify the complete archive against its SHA-256 manifest."""

import argparse
import json
import zipfile

from package_v01_07 import ROOT, digest, entry, sources, write

OUT = ROOT / "artifacts/v01-07-r1"
ARCHIVE = ROOT / "V01-07-R1-REVIEW.zip"
INSTALLER = OUT / "AI Notes V01-07-R1 x64-setup.exe"
BASELINE = ROOT / "artifacts/v01-07"
MIGRATIONS = (
    "backend/migrations/versions/0001_notes.py",
    "backend/migrations/versions/0002_folders.py",
)
BASELINE_EVIDENCE = (
    "API.md", "COMMANDS.md",
    "source-hashes.json", "build-manifest.json", "review-sha256.json", "workspace-performance.json",
    "backend.xml", "browser.xml", "desktop.xml", "frontend.xml", "frozen.xml",
    "backend.log", "browser.log", "desktop.log", "frontend.log", "frozen.log",
)


def manifest():
    installation = json.loads((OUT / "install-evidence.json").read_text(encoding="utf-8-sig"))
    host = OUT / "install-release-final/ai-notes.exe"
    sidecar = host.parent / "sidecar/ai-notes-sidecar.exe"
    assert installation["exit_code"] == 0 and installation["registration_restored"]
    assert installation["installer_sha256"] == entry(INSTALLER)["sha256"]
    assert entry(sidecar) == entry(ROOT / "backend/dist/ai-notes-sidecar/ai-notes-sidecar.exe")
    original = json.loads((BASELINE / "source-hashes.json").read_text(encoding="utf-8-sig"))
    migration_hashes = {name: entry(ROOT / name) for name in MIGRATIONS}
    assert all(expected == original[name] for name, expected in migration_hashes.items())
    build = {
        "stage": "V01-07-R1",
        "installer": entry(INSTALLER),
        "installed_host": entry(host),
        "installed_sidecar": entry(sidecar),
        "release_host": entry(ROOT / "src-tauri/target/release/ai-notes.exe"),
        "unchanged_migrations": migration_hashes,
    }
    write(OUT / "build-manifest.json", build)
    return build


def package():
    build = manifest()
    files = sources()
    files["scripts/package_v01_07_r1.py"] = ROOT / "scripts/package_v01_07_r1.py"
    write(OUT / "source-hashes.json", {name: entry(path) for name, path in files.items()})
    for path in OUT.iterdir():
        if path.is_file() and (
            path == INSTALLER or path.suffix in {".json", ".xml", ".log", ".md", ".png"}
        ) and path.name not in {"archive-manifest.json", "review-sha256.json"}:
            files[path.relative_to(ROOT).as_posix()] = path
    for name in BASELINE_EVIDENCE:
        path = BASELINE / name
        files[path.relative_to(ROOT).as_posix()] = path

    hashes = {name: entry(path) for name, path in sorted(files.items())}
    hash_file = OUT / "archive-manifest.json"
    write(hash_file, hashes)
    temp = ARCHIVE.with_suffix(".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, name)
        archive.write(hash_file, "archive-manifest.json")
    with zipfile.ZipFile(temp) as archive:
        assert archive.testzip() is None
        assert len(archive.namelist()) == len(hashes) + 1 == len(set(archive.namelist()))
        for name, expected in hashes.items():
            data = archive.read(name)
            assert len(data) == expected["bytes"] and digest(data) == expected["sha256"], name
        assert not any(name.endswith((".sqlite3", ".db", ".env")) for name in archive.namelist())
    temp.replace(ARCHIVE)
    result = {"archive": entry(ARCHIVE), "files_verified": len(hashes), "installer": build["installer"]}
    write(OUT / "review-sha256.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest-only", action="store_true")
    if parser.parse_args().manifest_only:
        manifest()
    else:
        package()
