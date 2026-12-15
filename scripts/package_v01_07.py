"""Assemble and verify the V01-07 source and evidence delivery."""

import argparse
import hashlib
import json
import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts/v01-07"
INSTALLER = OUT / "AI Notes V01-07 x64-setup.exe"
ARCHIVE = ROOT / "V01-07-REVIEW.zip"
ROOT_NAMES = (
    ".gitignore", "AGENTS.md", "ARCHITECTURE.md", "IMPLEMENTATION.md", "PERFORMANCE_REPORT.md",
    "PRD.md", "PROJECT_HANDOFF.md", "README.md", "REVIEW_NOTES.md", "ROADMAP.md", "TECH_RESEARCH.md",
    "TEST_REPORT.md", "build.ps1", "eslint.config.mjs", "index.html", "package.json", "pnpm-lock.yaml",
    "pnpm-workspace.yaml", "tsconfig.json", "vite.config.ts", "vitest.config.ts",
)
SOURCE_DIRS = {
    "src": {".ts", ".tsx", ".css"},
    "src-tauri/src": {".rs"},
    "src-tauri/capabilities": {".json"},
    "src-tauri/icons": {".ico", ".png", ".icns"},
    "backend/database": {".py"},
    "backend/notes": {".py", ".json"},
    "backend/migrations": {".py", ".mako"},
    "backend/tests": {".py"},
    "tests/browser": {".py"},
    "tests/desktop": {".py", ".toml", ".lock"},
    ".github": {".yml"},
}
FILES = (
    "src-tauri/Cargo.toml", "src-tauri/Cargo.lock", "src-tauri/build.rs",
    "src-tauri/tauri.conf.json", "backend/pyproject.toml", "backend/uv.lock",
    "backend/alembic.ini", "backend/sidecar.py", "backend/build.ps1",
    "scripts/build_v01_07.ps1", "scripts/install_v01_05.ps1",
    "scripts/performance_samples.py", "scripts/performance_v01_06.py",
    "scripts/performance_v01_07.py", "scripts/package_v01_07.py",
)
BASELINE = (
    "IMPLEMENTATION.md", "PERFORMANCE_REPORT.md", "startup-performance.json",
    "database-performance.json", "build-manifest.json",
)
HISTORICAL_MIGRATION_SHA256 = "ADC610A74D97E1E5EFBCF31B3110A2E8A5C8606EB7D5CF8D4862A2416EFF0C31"


def digest(data):
    return hashlib.sha256(data).hexdigest().upper()


def entry(path):
    return {"sha256": digest(path.read_bytes()), "bytes": path.stat().st_size}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sources():
    result = {name: ROOT / name for name in (*ROOT_NAMES, *FILES)}
    for directory, endings in SOURCE_DIRS.items():
        for path in (ROOT / directory).rglob("*"):
            name = path.relative_to(ROOT)
            if path.is_file() and path.suffix in endings and all(
                not part.startswith(".") or part == ".github" for part in name.parts
            ) and "__pycache__" not in name.parts:
                result[name.as_posix()] = path
    return dict(sorted(result.items()))


def manifest():
    default_host = OUT / "install-release-final/ai-notes.exe"
    host = Path(os.environ.get("AI_NOTES_DESKTOP_EXE", default_host))
    sidecar = Path(os.environ.get("AI_NOTES_SIDECAR_EXE", host.parent / "sidecar/ai-notes-sidecar.exe"))
    original_migration = ROOT / "V01-06-R1-REVIEW.zip"
    baseline_hash = HISTORICAL_MIGRATION_SHA256
    if original_migration.exists():
        with zipfile.ZipFile(original_migration) as archive:
            baseline_file = next(name for name in archive.namelist() if name.endswith(
                "backend/migrations/versions/0001_notes.py"
            ))
            assert digest(archive.read(baseline_file)) == baseline_hash
    historical = ROOT / "backend/migrations/versions/0001_notes.py"
    assert entry(historical)["sha256"] == baseline_hash
    installed_result = json.loads((OUT / "install-evidence.json").read_text(encoding="utf-8-sig"))
    assert installed_result["installer_sha256"] == entry(INSTALLER)["sha256"]
    assert installed_result["exit_code"] == 0
    assert entry(sidecar) == entry(ROOT / "backend/dist/ai-notes-sidecar/ai-notes-sidecar.exe")
    build = {
        "stage": "V01-07",
        "installer": entry(INSTALLER),
        "installed_host": entry(host),
        "installed_sidecar": entry(sidecar),
        "release_host": entry(ROOT / "src-tauri/target/release/ai-notes.exe"),
        "historical_migration_unchanged": baseline_hash,
        "sidecar_resources": {
            path.relative_to(sidecar.parent).as_posix(): entry(path)
            for path in sorted(sidecar.parent.rglob("*")) if path.is_file()
        },
    }
    write(OUT / "build-manifest.json", build)
    return build


def package():
    build = manifest()
    available = sources()
    write(OUT / "source-hashes.json", {name: entry(path) for name, path in available.items()})
    files = dict(available)
    for path in sorted(OUT.iterdir()):
        if path.is_file() and (
            path.suffix in {".md", ".json", ".xml", ".log", ".png"} or path == INSTALLER
        ) and path.name not in {"archive-manifest.json", "review-sha256.json"}:
            files[path.relative_to(ROOT).as_posix()] = path
    for name in BASELINE:
        source = ROOT / "artifacts/v01-06-r1" / name
        files[f"artifacts/v01-06-r1/{name}"] = source
    hashes = {name: entry(path) for name, path in sorted(files.items())}
    manifest_file = OUT / "archive-manifest.json"
    write(manifest_file, hashes)
    temp = ARCHIVE.with_suffix(".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zip_:
        for name, path in sorted(files.items()):
            zip_.write(path, name)
        zip_.write(manifest_file, "archive-manifest.json")
    with zipfile.ZipFile(temp) as zip_:
        assert zip_.testzip() is None
        assert len(zip_.namelist()) == len(hashes) + 1 == len(set(zip_.namelist()))
        for name, expected in hashes.items():
            data = zip_.read(name)
            assert len(data) == expected["bytes"] and digest(data) == expected["sha256"], name
        assert not any(name.endswith((".sqlite3", ".db", ".env")) for name in zip_.namelist())
    temp.replace(ARCHIVE)
    result = {"archive": entry(ARCHIVE), "files_verified": len(hashes), "installer": build["installer"]}
    write(OUT / "review-sha256.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest-only", action="store_true")
    args = parser.parse_args()
    if args.manifest_only:
        manifest()
    else:
        package()
