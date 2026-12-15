"""Engine, per-operation sessions and the exclusive database owner."""

import errno
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.exc import DBAPIError, TimeoutError
from sqlalchemy.orm import Session, sessionmaker

from database.errors import DatabaseError

BUSY_MS = 1500


def database_error(error: DBAPIError | sqlite3.Error, *, detailed: bool = False) -> DatabaseError:
    cause = error.orig if isinstance(error, DBAPIError) else error
    code = getattr(cause, "sqlite_errorcode", 0)
    if code & 255 in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return DatabaseError("database_busy")
    if detailed and code & 255 == sqlite3.SQLITE_FULL:
        return DatabaseError("database_full")
    if detailed and code & 255 == sqlite3.SQLITE_READONLY:
        return DatabaseError("database_readonly")
    return DatabaseError("database_unavailable")


@contextmanager
def transaction(sessions: sessionmaker[Session], *, write: bool = False) -> Iterator[Session]:
    try:
        with sessions.begin() as session:
            if write:
                session.connection(execution_options={"sqlite_immediate": True})
            yield session
    except DBAPIError as error:
        raise database_error(error, detailed=True) from error
    except TimeoutError as error:
        raise DatabaseError("database_busy") from error


def make_engine(path: Path) -> Engine:
    engine = create_engine(
        URL.create("sqlite+pysqlite", database=str(path)),
        connect_args={"timeout": BUSY_MS / 1000},
        pool_size=2,
        max_overflow=0,
        pool_timeout=2,
        hide_parameters=True,
    )

    @event.listens_for(engine, "connect")
    def configure(connection: sqlite3.Connection, _record: object) -> None:
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        connection.execute("PRAGMA synchronous=FULL")

    @event.listens_for(engine, "begin")
    def begin(connection) -> None:
        connection.exec_driver_sql(
            "BEGIN IMMEDIATE"
            if connection.get_execution_options().get("sqlite_immediate")
            else "BEGIN"
        )

    return engine


@contextmanager
def exclusive_owner(path: Path) -> Iterator[None]:
    # The file remains in place so every process locks the same filesystem object.
    with path.open("a+b") as owner:
        if sys.platform == "win32":
            import msvcrt

            def acquire() -> None:
                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)

            def release() -> None:
                msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire() -> None:
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release() -> None:
                fcntl.flock(owner, fcntl.LOCK_UN)

        deadline = monotonic() + 0.5
        while True:
            try:
                owner.seek(0)
                acquire()
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if monotonic() >= deadline:
                    raise DatabaseError("database_busy") from error
                sleep(0.025)
        try:
            yield
        finally:
            owner.seek(0)
            release()


@contextmanager
def open_database(root: Path, *, migrations: Path | None = None):
    from database.migration import initialize

    try:
        data = root / "data"
        data.mkdir(parents=True, exist_ok=True)
        with exclusive_owner(data / "owner.lock"):
            database = data / "notes.sqlite3"
            engine = make_engine(database)
            try:
                initialize(engine, database, root / "backups", migrations)
                yield sessionmaker(bind=engine, expire_on_commit=False)
            finally:
                engine.dispose()
    except (DBAPIError, sqlite3.Error) as error:
        raise database_error(error) from error
    except OSError as error:
        raise DatabaseError("database_unavailable") from error
