"""SQLite's online backup API copies committed pages, including WAL content."""

import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from time import monotonic


def copy_database(source: Path, destination: Path) -> None:
    deadline = monotonic() + 6

    def progress(status: int, _remaining: int, _total: int) -> None:
        if status != sqlite3.SQLITE_DONE and monotonic() >= deadline:
            raise TimeoutError("SQLite backup deadline exceeded")

    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1.5)) as reader,
        closing(sqlite3.connect(destination, timeout=1.5)) as writer,
    ):
        writer.execute("PRAGMA synchronous=FULL")
        reader.backup(writer, pages=64, progress=progress, sleep=0.025)


def backup_identity(source: Path, staging: Path | None = None) -> dict[str, int | str]:
    """Hash the backup bytes and optionally stage exactly those bytes for recovery."""
    deadline = monotonic() + 6
    digest = sha256()
    size = 0
    with source.open("rb") as reader:
        writer = staging.open("xb") if staging is not None else None
        try:
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                if monotonic() >= deadline:
                    raise TimeoutError("SQLite backup identity deadline exceeded")
                digest.update(chunk)
                size += len(chunk)
                if writer is not None:
                    writer.write(chunk)
        finally:
            if writer is not None:
                writer.close()
    return {"size_bytes": size, "sha256": digest.hexdigest()}
