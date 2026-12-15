import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer, MetaData
from test_database import EMPTY, db_path, migration_tree, row_state, seed, seed_historical

from database.backup import copy_database
from database.engine import open_database
from database.errors import DatabaseError
from notes.service import NoteService


@pytest.mark.parametrize(
    "fault",
    ["missing", "damaged", "revision", "missing_table", "replacement", "wrong_hash", "legacy"],
)
def test_recovery_rejects_invalid_backup_without_touching_live_database(tmp_path, fault):
    original = seed_historical(tmp_path)
    live = db_path(tmp_path)
    backups = tmp_path / "backups"
    backups.mkdir()
    backup = backups / ("a" * 32 + ".sqlite3")
    copy_database(live, backup)

    # Cover structural checks independently of digest verification.
    if fault in {"revision", "missing_table"}:
        with closing(sqlite3.connect(backup)) as connection, connection:
            connection.execute("DROP TABLE notes")
            if fault == "revision":
                connection.execute("UPDATE alembic_version SET version_num='unknown'")
    if fault == "damaged":
        backup.write_bytes(b"invalid test backup")
    info = {
        "format": 1,
        "phase": "pending",
        "backup": backup.name,
        "revision": ["0001_notes"],
        "size_bytes": backup.stat().st_size,
        "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
    }
    if fault == "missing":
        backup.unlink()
    elif fault == "replacement":
        other = tmp_path / "another-profile"
        seed_historical(other)
        replacement = db_path(other).read_bytes()
        assert len(replacement) == info["size_bytes"]
        backup.write_bytes(replacement)
    elif fault == "wrong_hash":
        info["sha256"] = "0" * 64
    elif fault == "legacy":
        info = {key: info[key] for key in ("phase", "backup", "revision")}
    marker = backups / "migration-state.json"
    marker.write_text(json.dumps(info), encoding="utf-8")
    before = live.read_bytes()
    before_rows = row_state(live)
    with pytest.raises(DatabaseError) as error, open_database(tmp_path):
        pytest.fail("unsafe recovery became ready")
    assert live.read_bytes() == before, "rejected recovery modified the original SQLite file"
    assert row_state(live) == before_rows
    assert before_rows[0][0][:2] == (original.id, original.revision)
    assert error.value.code == "recovery_failed"
    assert json.loads(marker.read_text(encoding="utf-8")) == info
    assert backup.exists() == (fault != "missing")


def test_recorded_historical_backup_restores_against_its_own_revision(tmp_path, monkeypatch):
    original = seed_historical(tmp_path)
    live = db_path(tmp_path)
    before = row_state(live)
    tree = migration_tree(
        tmp_path,
        """
    op.add_column('notes', sa.Column('future_field', sa.Integer, nullable=False, server_default='0'))
""",
    )
    with open_database(tmp_path, migrations=tree) as sessions:
        NoteService(sessions).update(original.id, original.revision, EMPTY)
    (backup,) = list((tmp_path / "backups").glob("*.sqlite3"))
    from database import schema

    current_table = schema.Note.__table__.to_metadata(MetaData())
    current_table.append_column(Column("future_field", Integer, nullable=False))
    monkeypatch.setattr(schema, "Note", SimpleNamespace(__table__=current_table))
    with (
        closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as read_only,
        pytest.raises(DatabaseError, match="^database_schema_mismatch$"),
    ):
        schema.verify_notes(read_only)

    assert row_state(live) != before
    marker = backup.parent / "migration-state.json"
    marker.write_text(
        json.dumps(
            {
                "format": 1,
                "phase": "pending",
                "backup": backup.name,
                "revision": ["0001_notes"],
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
                "size_bytes": backup.stat().st_size,
            }
        ),
        encoding="utf-8",
    )
    with (
        pytest.raises(DatabaseError, match="^migration_failed$"),
        open_database(tmp_path, migrations=tree),
    ):
        pytest.fail("an older recovered database became ready")
    assert row_state(live) == before
    assert json.loads(marker.read_text(encoding="utf-8"))["phase"] == "restored"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("typeof(revision) = 'integer' AND revision >= 1", "1 = 1"),
        (
            "typeof(revision) = 'integer' AND revision >= 1",
            "typeof(revision) = 'INTEGER' AND revision >= 1",
        ),
        ("title VARCHAR(200) NOT NULL", "title INTEGER NOT NULL"),
        ("title VARCHAR(200) NOT NULL", "title VARCHAR(200)"),
        ("PRIMARY KEY (id)", "UNIQUE (id)"),
        (
            "CONSTRAINT ck_note_revision CHECK (typeof(revision) = 'integer' AND revision >= 1)",
            "/* removed */ CHECK (1 = 1)",
        ),
        (
            "CONSTRAINT ck_note_revision CHECK (typeof(revision) = 'integer' AND revision >= 1)",
            "/* CONSTRAINT ck_note_revision CHECK (typeof(revision) = 'integer' AND revision >= 1) */ CHECK (1 = 1)",
        ),
    ],
)
def test_drift_refuses_ready_and_preserves_rows(tmp_path, old, new):
    seed(tmp_path)
    path = db_path(tmp_path)
    rewrite_ddl(path, old, new)
    before = path.read_bytes()
    rows = row_state(path)
    with pytest.raises(DatabaseError) as error, open_database(tmp_path):
        pytest.fail("drifted schema became ready")
    assert error.value.code == "database_schema_mismatch"
    assert path.read_bytes() == before and row_state(path) == rows


def rewrite_ddl(path, old, new):
    with closing(sqlite3.connect(path)) as connection, connection:
        sql = connection.execute("SELECT sql FROM sqlite_schema WHERE name='notes'").fetchone()[0]
        assert sql.count(old) == 1
        connection.execute("PRAGMA writable_schema=ON")
        connection.execute(
            "UPDATE sqlite_schema SET sql=? WHERE name='notes'", (sql.replace(old, new),)
        )
        connection.execute("PRAGMA schema_version=99")


def test_real_schema_accepts_case_and_spacing_variations(tmp_path):
    expected = seed(tmp_path)
    rewrite_ddl(
        db_path(tmp_path),
        "typeof(revision) = 'integer' AND revision >= 1",
        " ( TYPEOF ( revision ) = 'integer'\n and revision >= 1 ) ",
    )
    with open_database(tmp_path) as sessions:
        assert NoteService(sessions).read(expected.id) == expected
