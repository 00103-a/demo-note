import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from database.backup import copy_database
from database.engine import make_engine, open_database
from database.errors import DatabaseError
from database.migration import config_for
from notes import repository
from notes.service import NoteRecord, NoteService, timestamp, validated_snapshot

BACKEND = Path(__file__).resolve().parents[1]
CASES = json.loads((BACKEND / "notes/editor-schema-cases.json").read_text(encoding="utf-8"))
EMPTY, MIXED = (item["snapshot"] for item in CASES["valid"])


def db_path(root):
    return root / "data/notes.sqlite3"


def check_error(code):
    return pytest.raises(DatabaseError, match=f"^{code}$")


def row_state(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        return (
            connection.execute("SELECT id, revision, content FROM notes").fetchall(),
            connection.execute("SELECT version_num FROM alembic_version").fetchone(),
            {row[0] for row in connection.execute("SELECT name FROM sqlite_master")},
        )


def seed(root):
    with open_database(root) as sessions:
        service = NoteService(sessions)
        note = service.create("  测试笔记  ", EMPTY)
        return service.update(note.id, 1, MIXED)


def seed_historical(root):
    path = db_path(root)
    path.parent.mkdir(parents=True)
    engine = make_engine(path)
    config = config_for()
    now = timestamp()
    note = NoteRecord(str(uuid4()), "测试笔记", validated_snapshot(MIXED), 2, now, now, None)
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0001_notes")
            connection.exec_driver_sql(
                "INSERT INTO notes VALUES (?,?,?,?,?,?,?)",
                (
                    note.id,
                    note.title,
                    json.dumps(note.snapshot.document),
                    1,
                    note.revision,
                    now,
                    now,
                ),
            )
    finally:
        engine.dispose()
    return note


def test_initialization_connection_settings_commit_and_reopen(tmp_path):
    root = tmp_path / "中文 数据"
    with open_database(root) as sessions:
        engine = sessions.kw["bind"]
        with engine.connect() as first, engine.connect() as second:
            for connection in (first, second):
                assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
                assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 1500
                assert connection.exec_driver_sql("PRAGMA synchronous").scalar() == 2
                assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "delete"
            assert engine.pool.checkedout() == 2
        assert engine.pool.checkedout() == 0
        notes = NoteService(sessions)
        note = notes.create("  中文测试  ", MIXED)
        assert note.title == "中文测试" and note.revision == 1
        assert note.created_at == note.updated_at and note.created_at.endswith("Z")
        assert notes.read(note.id).snapshot.model_dump() == MIXED
        assert engine.pool.checkedout() == 0
        assert not (root / "backups").exists()
    assert engine.pool.checkedin() == 0
    with open_database(root) as sessions:
        notes = NoteService(sessions)
        assert notes.read(note.id) == note
        assert not (root / "backups").exists()
    assert row_state(db_path(root))[1] == ("0003_save_receipts",)


@pytest.mark.parametrize("case", CASES["invalid"], ids=lambda item: item["label"])
def test_invalid_document_does_not_write(tmp_path, case):
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        original = notes.create("测试", MIXED)
        with check_error("invalid_document"):
            notes.update(original.id, 1, case["snapshot"])
        assert notes.read(original.id) == original


def test_constraints_and_nonexistent_notes(tmp_path):
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        note = notes.create("测试", EMPTY)
        for statement in (
            "UPDATE notes SET title=' '",
            "UPDATE notes SET revision=0",
            "UPDATE notes SET revision=1.5",
            "UPDATE notes SET content='[]'",
            "UPDATE notes SET content_schema_version=0",
            "UPDATE notes SET id='short'",
            "UPDATE notes SET updated_at='yesterday'",
        ):
            with pytest.raises(IntegrityError), sessions.begin() as session:
                session.connection().exec_driver_sql(statement)
        with check_error("invalid_title"):
            notes.create(" \t ", EMPTY)
        for revision in (True, 0, -1, 1.0, 2**63 - 1):
            with check_error("invalid_revision"):
                notes.update(note.id, revision, EMPTY)
        for operation in (lambda: notes.read("missing"), lambda: notes.update("missing", 1, EMPTY)):
            with check_error("note_not_found"):
                operation()
        assert notes.read(note.id) == note


def test_rollback_after_sql_update(tmp_path, monkeypatch):
    original = seed(tmp_path)
    update = repository.update_content

    def interrupt(*args):
        assert update(*args) == 1
        raise RuntimeError("test rollback after update and before commit")

    monkeypatch.setattr(repository, "update_content", interrupt)
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        with pytest.raises(RuntimeError, match="test rollback"):
            notes.update(original.id, 2, EMPTY)
        assert notes.read(original.id) == original
    assert row_state(db_path(tmp_path))[0][0][1] == 2


def test_concurrent_sessions_stale_and_repeat(tmp_path):
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        note = notes.create("测试", EMPTY)
        barrier = Barrier(2)

        def write(content):
            previous = notes.read(note.id)
            assert previous.revision == 1
            barrier.wait(timeout=5)
            try:
                return notes.update(note.id, previous.revision, content)
            except DatabaseError as error:
                return error.code

        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(write, [MIXED, EMPTY]))
        assert results.count("revision_conflict") == 1
        winner = next(value for value in results if value != "revision_conflict")
        assert notes.read(note.id) == winner and winner.revision == 2
        with check_error("revision_conflict"):
            notes.update(note.id, 1, EMPTY)
        assert notes.read(note.id) == winner


def test_sqlite_writer_lock_is_not_revision_conflict(tmp_path):
    original = seed(tmp_path)
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        with closing(sqlite3.connect(db_path(tmp_path), isolation_level=None)) as locker:
            locker.execute("BEGIN IMMEDIATE")
            with check_error("database_busy"):
                notes.update(original.id, 2, EMPTY)
        assert notes.read(original.id) == original
        assert notes.update(original.id, 2, EMPTY).revision == 3


def test_unsupported_versions_and_invalid_database(tmp_path):
    path = tmp_path / "data"
    path.mkdir()
    db = db_path(tmp_path)
    original = b"invalid SQLite database for test"
    db.write_bytes(original)
    with check_error("database_unavailable"), open_database(tmp_path):
        pytest.fail("invalid database became ready")
    assert db.read_bytes() == original
    db.unlink()  # pytest-created fixture
    seed(tmp_path)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("UPDATE alembic_version SET version_num='future'")
    before = db.read_bytes()
    with check_error("database_version_unsupported"), open_database(tmp_path):
        pytest.fail("future version became ready")
    assert db.read_bytes() == before
    assert not (tmp_path / "backups").exists()


def test_readonly_database_cannot_become_ready_for_migration(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    db = db_path(tmp_path)
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("VACUUM")
    before = db.read_bytes()
    db.chmod(0o444)
    try:
        with check_error("migration_failed"), open_database(tmp_path):
            pytest.fail("read-only database was migrated")
    finally:
        db.chmod(0o666)
    assert db.read_bytes() == before


def test_consistent_backup_includes_pages_in_wal(tmp_path):
    source = tmp_path / "wal-source.sqlite3"
    target = tmp_path / "copied.sqlite3"
    with closing(sqlite3.connect(source)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE fixture(value TEXT)")
        connection.execute("INSERT INTO fixture VALUES ('已提交测试')")
        connection.commit()
        assert source.with_name(source.name + "-wal").stat().st_size > 0
        with closing(sqlite3.connect(source, timeout=0)) as second:
            assert second.execute("SELECT value FROM fixture").fetchone() == ("已提交测试",)
        copy_database(source, target)
        with closing(sqlite3.connect(target)) as check:
            assert check.execute("SELECT value FROM fixture").fetchone() == ("已提交测试",)


def migration_tree(root, action):
    target = root / "test-migrations"
    shutil.copytree(BACKEND / "migrations", target, ignore=shutil.ignore_patterns("__pycache__"))
    script = """from alembic import op
import sqlalchemy as sa
revision = '0002_test'
down_revision = '0003_save_receipts'
branch_labels = depends_on = None
def upgrade():
    op.create_table('only_in_test_migration', sa.Column('id', sa.Integer, primary_key=True))
"""
    (target / "versions/test_0002.py").write_text(script + action, encoding="utf-8")
    return target


def test_previous_revision_upgrades_preserving_rows(tmp_path):
    original = seed_historical(tmp_path)
    fingerprint = row_state(db_path(tmp_path))[0]
    migrations = migration_tree(tmp_path, "")
    with open_database(tmp_path, migrations=migrations) as sessions:
        assert NoteService(sessions).read(original.id) == original
    current = row_state(db_path(tmp_path))
    assert current[:2] == (fingerprint, ("0002_test",))
    backups = list((tmp_path / "backups").glob("*.sqlite3"))
    assert len(backups) == 1
    assert row_state(backups[0])[:2] == (fingerprint, ("0001_notes",))
    with open_database(tmp_path, migrations=migrations):
        pass
    assert list((tmp_path / "backups").glob("*.sqlite3")) == backups


def test_failed_backup_stops_upgrade(tmp_path, monkeypatch):
    seed_historical(tmp_path)
    from database import migration

    def fail(*_):
        raise PermissionError("test backup failure")

    monkeypatch.setattr(migration, "copy_database", fail)
    migrations = migration_tree(tmp_path, "")
    before = row_state(db_path(tmp_path))
    with check_error("backup_failed"), open_database(tmp_path, migrations=migrations):
        pytest.fail("missing backup was ignored")
    assert row_state(db_path(tmp_path)) == before


def test_failed_migration_recovers_and_blocks_retry(tmp_path):
    seed_historical(tmp_path)
    migrations = migration_tree(tmp_path, "    raise RuntimeError('after DDL')\n")
    before = row_state(db_path(tmp_path))
    for _ in range(2):
        with check_error("migration_failed"), open_database(tmp_path, migrations=migrations):
            pytest.fail("an incompatible database became ready")
        assert row_state(db_path(tmp_path)) == before
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1
    marker = json.loads((tmp_path / "backups/migration-state.json").read_text())
    assert marker["phase"] == "restored"


def test_child_process_killed_during_migration_and_other_process_blocked(tmp_path):
    seed_historical(tmp_path)
    before = row_state(db_path(tmp_path))
    flag = tmp_path / "migration-held"
    migrations = migration_tree(
        tmp_path,
        f"    import time\n    from pathlib import Path\n"
        f"    op.get_bind().exec_driver_sql('COMMIT')\n"
        f"    Path({str(flag)!r}).touch()\n    time.sleep(60)\n",
    )
    env = dict(os.environ, PYTHONPATH=str(BACKEND))
    code = (
        "import sys\nfrom pathlib import Path\nfrom database.engine import open_database\n"
        "with open_database(Path(sys.argv[1]), migrations=Path(sys.argv[2])): pass"
    )
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(migrations)], env=env)
    try:
        deadline = time.monotonic() + 10
        while not flag.exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.025)
        assert "only_in_test_migration" in row_state(db_path(tmp_path))[2]
        metadata = json.loads((tmp_path / "backups/migration-state.json").read_text())
        backup = tmp_path / "backups" / metadata["backup"]
        assert metadata["format"] == 1 and metadata["revision"] == ["0001_notes"]
        assert metadata["size_bytes"] == backup.stat().st_size
        assert metadata["sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()

        with check_error("database_busy"), open_database(tmp_path, migrations=migrations):
            pytest.fail("another process owned the database")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
    with check_error("migration_failed"), open_database(tmp_path, migrations=migrations):
        pytest.fail("interrupted migration became ready")
    assert row_state(db_path(tmp_path)) == before


def test_restore_failure_keeps_original_and_backup(tmp_path, monkeypatch):
    seed_historical(tmp_path)
    from database import migration

    original_copy = migration.copy_database
    db = db_path(tmp_path)

    def break_restore(source, destination):
        if destination == db:
            raise PermissionError("test restore failure")
        original_copy(source, destination)

    monkeypatch.setattr(migration, "copy_database", break_restore)
    migrations = migration_tree(tmp_path, "    raise RuntimeError('after DDL')\n")
    before = row_state(db)
    for _ in range(2):
        with check_error("recovery_failed"), open_database(tmp_path, migrations=migrations):
            pytest.fail("failed recovery became ready")
        assert row_state(db) == before
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1


def test_readonly_head_cannot_become_ready(tmp_path):
    seed(tmp_path)
    db = db_path(tmp_path)
    before = db.read_bytes()
    db.chmod(0o444)
    try:
        with check_error("database_unavailable"), open_database(tmp_path):
            pytest.fail("read-only head became ready")
    finally:
        db.chmod(0o666)
    assert db.read_bytes() == before
