"""Offline schema initialization and persistent migration recovery state."""

import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, inspect

from database.backup import backup_identity, copy_database
from database.errors import DatabaseError
from database.schema import verify_notes

LOGGER = logging.getLogger("ai_notes_diagnostics")
RESOURCES = Path(__file__).resolve().parents[1]


def config_for(migrations: Path | None = None) -> Config:
    config = Config(str(RESOURCES / "alembic.ini"))
    if migrations is not None:
        config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    return config


def state(connection: Connection) -> tuple[str, ...]:
    return MigrationContext.configure(connection).get_current_heads()


def validate(connection: Connection, revision: tuple[str, ...]) -> None:
    if connection.exec_driver_sql("PRAGMA quick_check").scalars().all() != ["ok"]:
        raise DatabaseError("database_unavailable")
    if state(connection) != revision:
        raise DatabaseError("migration_failed")


def verify_head(connection: Connection, head: tuple[str, ...]) -> None:
    validate(connection, head)
    verify_notes(connection.connection.driver_connection)


def update_marker(path: Path, info: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(info, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def verify_historical_backup(backup: Path, revision: str) -> None:
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True, timeout=1.5)) as check:
        if check.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("backup is not a standalone rollback-journal database")
        if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("backup failed integrity check")
        if (
            check.execute(
                "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='alembic_version'"
            ).fetchone()
            is None
        ):
            raise ValueError("backup has no migration version table")
        if check.execute("SELECT version_num FROM alembic_version").fetchall() != [(revision,)]:
            raise ValueError("backup did not match source revision")
        verify_notes(check, historical_revision=revision)


def restore(engine: Engine, database: Path, marker: Path, info: dict) -> None:
    if info.get("phase") == "restored":
        raise DatabaseError("migration_failed")
    if info.get("phase") != "pending":
        raise DatabaseError("recovery_failed")
    engine.dispose()
    try:
        name = info["backup"]
        revision = info["revision"]
        sha = info.get("sha256")
        size = info.get("size_bytes")
        if (
            type(info.get("format")) is not int
            or info["format"] != 1
            or not isinstance(name, str)
            or not re.fullmatch(r"[0-9a-f]{32}\.sqlite3", name)
            or not isinstance(revision, (list, tuple))
            or len(revision) != 1
            or not isinstance(revision[0], str)
            or not isinstance(sha, str)
            or not re.fullmatch("[0-9a-f]{64}", sha)
            or type(size) is not int
            or size <= 0
        ):
            raise ValueError("unverifiable backup identity")
        started = perf_counter()
        backup = marker.parent / name
        if backup.is_symlink() or not backup.is_file() or backup.stat().st_size != size:
            raise ValueError("backup file is missing or has changed")
        # Validate a private copy of exactly the hashed bytes. A later change
        # at the original backup path cannot change what SQLite restores.
        with TemporaryDirectory(prefix="restore-", dir=marker.parent) as directory:
            staged = Path(directory) / name
            if backup_identity(backup, staged) != {"sha256": sha, "size_bytes": size}:
                raise ValueError("backup identity mismatch")
            verify_historical_backup(staged, revision[0])
            update_marker(marker, {**info, "phase": "restoring"})
            copy_database(staged, database)
        with engine.connect() as connection:
            validate(connection, tuple(revision))
            verify_notes(connection.connection.driver_connection, historical_revision=revision[0])
        update_marker(marker, {**info, "phase": "restored"})
        LOGGER.info(
            json.dumps(
                {
                    "event": "migration_restored",
                    "elapsed_ms": round((perf_counter() - started) * 1000, 2),
                }
            )
        )
    except Exception as error:
        raise DatabaseError("recovery_failed") from error
    raise DatabaseError("migration_failed")


def migrate(engine: Engine, configuration: Config, head: tuple[str, ...]) -> None:
    with engine.begin() as connection:
        configuration.attributes["connection"] = connection
        try:
            command.upgrade(configuration, "head")
            verify_head(connection, head)
        finally:
            configuration.attributes.pop("connection", None)


def initialize(engine: Engine, database: Path, backups: Path, migrations: Path | None) -> None:
    started = perf_counter()
    configuration = config_for(migrations)
    scripts = ScriptDirectory.from_config(configuration)
    head = (scripts.get_current_head(),)
    marker = backups / "migration-state.json"
    if marker.exists():
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(info, dict):
                raise TypeError("invalid recovery marker")
        except (OSError, TypeError, ValueError) as error:
            raise DatabaseError("recovery_failed") from error
        restore(engine, database, marker, info)

    with engine.connect() as connection:
        current = state(connection)
        objects = inspect(connection).get_table_names()
        if not current and (
            set(objects) - {"alembic_version"} or inspect(connection).get_view_names()
        ):
            raise DatabaseError("database_version_unsupported")
        known = {step.revision for step in scripts.walk_revisions()}
        if len(current) > 1 or any(revision not in known for revision in current):
            raise DatabaseError("database_version_unsupported")
        if current == head:
            # Reject drift before modifying journal mode or taking a write lock.
            verify_notes(connection.connection.driver_connection)
        validate(connection, current)

    # Python 3.14.0 ships SQLite 3.50.4, which predates the WAL reset fix.
    engine.dispose()
    with closing(sqlite3.connect(database, timeout=1.5)) as connection:
        if connection.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise DatabaseError("database_busy")

    if current != head:
        if current:
            backup_started = perf_counter()
            try:
                backups.mkdir(parents=True, exist_ok=True)
                backup = backups / f"{uuid4().hex}.sqlite3"
                with TemporaryDirectory(prefix="backup-", dir=backups) as directory:
                    staged = Path(directory) / backup.name
                    copy_database(database, staged)
                    verify_historical_backup(staged, current[0])
                    info = {
                        "format": 1,
                        "phase": "pending",
                        "backup": backup.name,
                        "revision": current,
                        **backup_identity(staged),
                    }
                    staged.replace(backup)
                update_marker(marker, info)
                LOGGER.info(
                    json.dumps(
                        {
                            "event": "migration_backup",
                            "elapsed_ms": round((perf_counter() - backup_started) * 1000, 2),
                        }
                    )
                )
            except (OSError, sqlite3.Error, ValueError, DatabaseError) as error:
                raise DatabaseError("backup_failed") from error
        try:
            migration_started = perf_counter()
            migrate(engine, configuration, head)
            LOGGER.info(
                json.dumps(
                    {
                        "event": "database_migrated",
                        "revision": head[0],
                        "elapsed_ms": round((perf_counter() - migration_started) * 1000, 2),
                    }
                )
            )
            if current:
                marker.unlink()
        except Exception as error:
            if current:
                restore(engine, database, marker, info)
            raise DatabaseError("migration_failed") from error
    with engine.begin() as connection:
        if current != head:
            verify_head(connection, head)
        # Ask SQLite to open a write transaction without changing a note.
        connection.exec_driver_sql("UPDATE notes SET revision = revision WHERE 0")
    LOGGER.info(
        json.dumps(
            {
                "event": "database_ready",
                "revision": head[0],
                "elapsed_ms": round((perf_counter() - started) * 1000, 2),
            }
        )
    )
