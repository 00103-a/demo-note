import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event
from test_database import EMPTY, MIXED, db_path, seed_historical

from database.engine import open_database
from database.errors import DatabaseError
from notes.service import NoteService


def test_retries_are_atomic_and_old_receipt_is_distinct_from_current_revision(tmp_path):
    request, next_request = str(uuid4()), str(uuid4())
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        note = notes.create("并发测试", EMPTY)
        barrier = Barrier(2)

        def save():
            barrier.wait(timeout=3)
            return notes.save(note.id, request, 1, MIXED)

        with ThreadPoolExecutor(2) as workers:
            first, second = workers.submit(save), workers.submit(save)
            results = [first.result(5), second.result(5)]
        assert {item["replayed"] for item in results} == {True, False}
        assert {item["revision"] for item in results} == {2}
        assert notes.read(note.id).snapshot.model_dump() == MIXED
        with pytest.raises(DatabaseError, match="^save_request_conflict$"):
            notes.save(note.id, request, 1, EMPTY)
        assert notes.save(note.id, next_request, 2, EMPTY)["revision"] == 3

    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        replay = notes.save(note.id, request, 1, MIXED)
        assert replay == {
            "id": note.id,
            "request_id": request,
            "revision": 2,
            "current_revision": 3,
            "replayed": True,
        }
        assert notes.read(note.id).snapshot.model_dump() == EMPTY
        assert notes.save_receipt(note.id, request)["revision"] == 2
        notes.acknowledge_save(note.id, request)
        with closing(sqlite3.connect(db_path(tmp_path))) as db:
            rows = dict(db.execute("SELECT id,acknowledged_at FROM save_receipts"))
            assert rows[request] and rows[next_request] is None
        notes.delete(note.id)
        with pytest.raises(DatabaseError, match="^note_not_found$"):
            notes.save(note.id, request, 1, MIXED)
        with closing(sqlite3.connect(db_path(tmp_path))) as db:
            assert db.execute("SELECT COUNT(*) FROM save_receipts").fetchone() == (0,)


def test_interrupted_receipt_insert_rolls_back_content_and_receipt(tmp_path):
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        note = notes.create("事务测试", EMPTY)
        request = str(uuid4())
        engine = sessions.kw["bind"]

        def fail(_conn, _cursor, statement, *args):
            if statement.startswith("INSERT INTO save_receipts"):
                raise RuntimeError("injected between receipt insert and commit")

        event.listen(engine, "after_cursor_execute", fail)
        try:
            with pytest.raises(RuntimeError, match="injected"):
                notes.save(note.id, request, 1, MIXED)
        finally:
            event.remove(engine, "after_cursor_execute", fail)
        assert notes.read(note.id) == note
        assert notes.save_receipt(note.id, request)["revision"] is None
        assert notes.save(note.id, request, 1, MIXED)["replayed"] is False


def seed_two(tmp_path):
    from alembic import command

    from database.engine import make_engine
    from database.migration import config_for

    original = seed_historical(tmp_path)
    engine = make_engine(db_path(tmp_path))
    try:
        with engine.begin() as connection:
            config = config_for()
            config.attributes["connection"] = connection
            command.upgrade(config, "0002_folders")
    finally:
        engine.dispose()
    return original


def test_historical_two_is_backed_up_before_three(tmp_path):
    original = seed_two(tmp_path)
    with open_database(tmp_path) as sessions:
        assert NoteService(sessions).read(original.id) == original
    (backup,) = list((tmp_path / "backups").glob("*.sqlite3"))
    with (
        closing(sqlite3.connect(backup)) as old,
        closing(sqlite3.connect(db_path(tmp_path))) as new,
    ):
        assert old.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0002_folders",
        )
        assert new.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0003_save_receipts",
        )
        assert (
            old.execute("SELECT * FROM notes").fetchall()
            == new.execute("SELECT * FROM notes").fetchall()
        )
        assert new.execute("SELECT * FROM save_receipts").fetchall() == []


def test_post_ddl_failure_restores_historical_two_and_refuses_ready(tmp_path, monkeypatch):
    import json

    from database import migration

    original = seed_two(tmp_path)
    original_migrate = migration.migrate

    def fail_after_commit(*args):
        original_migrate(*args)
        with closing(sqlite3.connect(db_path(tmp_path))) as database:
            assert database.execute("SELECT version_num FROM alembic_version").fetchone() == (
                "0003_save_receipts",
            )
        raise RuntimeError("failure after migration commit")

    monkeypatch.setattr(migration, "migrate", fail_after_commit)
    with pytest.raises(DatabaseError, match="^migration_failed$"), open_database(tmp_path):
        pytest.fail("failed migration must not enter Ready")
    backup_dir = tmp_path / "backups"
    state = json.loads((backup_dir / "migration-state.json").read_text())
    assert state["phase"] == "restored" and state["revision"] == ["0002_folders"]
    with (
        closing(sqlite3.connect(backup_dir / state["backup"])) as old,
        closing(sqlite3.connect(db_path(tmp_path))) as restored,
    ):
        assert restored.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0002_folders",
        )
        assert (
            restored.execute("SELECT * FROM notes").fetchall()
            == old.execute("SELECT * FROM notes").fetchall()
        )
        assert restored.execute("SELECT id, title, revision FROM notes").fetchone() == (
            original.id,
            original.title,
            original.revision,
        )
        assert (
            restored.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'save_receipts'"
            ).fetchone()
            is None
        )


def test_sidecar_exits_after_commit_before_http_response(tmp_path):
    import http.client
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    from urllib.request import ProxyHandler, Request, build_opener

    from test_sidecar import TOKEN, read_bootstrap

    with open_database(tmp_path) as sessions:
        note = NoteService(sessions).create("提交后退出", EMPTY)
    request_id = str(uuid4())
    script = """
import os
import sidecar
from notes.service import NoteService
real_save = NoteService.save
def crash_after_commit(self, *args):
    real_save(self, *args)
    os._exit(81)
NoteService.save = crash_after_commit
raise SystemExit(sidecar.main())
"""
    backend = Path(__file__).resolve().parents[1]
    with subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=backend,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=dict(os.environ),
    ) as child:
        try:
            child.stdin.write(json.dumps({"token": TOKEN, "data_directory": str(tmp_path)}) + "\n")
            child.stdin.close()
            port = read_bootstrap(child)
            network = build_opener(ProxyHandler({}))
            request = Request(
                f"http://127.0.0.1:{port}/api/notes/{note.id}/content",
                data=json.dumps(
                    {"expected_revision": 1, "request_id": request_id, "snapshot": MIXED}
                ).encode(),
                headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
                method="PUT",
            )
            with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
                network.open(request, timeout=5)
            assert child.wait(5) == 81
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(5)
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        assert notes.read(note.id).snapshot.model_dump() == MIXED
        assert notes.read(note.id).revision == 2
        assert notes.save_receipt(note.id, request_id)["revision"] == 2
        assert notes.save(note.id, request_id, 1, MIXED)["replayed"]
        assert notes.read(note.id).revision == 2


def test_folder_preview_cannot_delete_revision_committed_during_save(tmp_path):
    from threading import Event, get_ident

    from notes.folders import FolderService

    with open_database(tmp_path) as sessions:
        notes, folders = NoteService(sessions), FolderService(sessions)
        folder = folders.create("级联事务", None)
        note = notes.create("在途保存", EMPTY, folder["id"])
        confirmation = folders.preview(folder["id"])["confirmation"]
        entered, release, deleting = Event(), Event(), Event()
        delete_thread = None
        engine = sessions.kw["bind"]

        def hold(_connection, _cursor, sql, *args):
            if sql.startswith("INSERT INTO save_receipts"):
                entered.set()
                assert release.wait(3)

        def delete():
            nonlocal delete_thread
            delete_thread = get_ident()
            return folders.delete(folder["id"], confirmation)

        def observe_begin(_connection, _cursor, sql, *args):
            if sql == "BEGIN IMMEDIATE" and get_ident() == delete_thread:
                deleting.set()

        event.listen(engine, "after_cursor_execute", hold)
        event.listen(engine, "before_cursor_execute", observe_begin)
        try:
            with ThreadPoolExecutor(2) as workers:
                request = str(uuid4())
                save = workers.submit(notes.save, note.id, request, 1, MIXED)
                try:
                    assert entered.wait(3)
                    pending = workers.submit(delete)
                    assert deleting.wait(3)
                finally:
                    release.set()
                assert save.result(timeout=5)["revision"] == 2
                with pytest.raises(DatabaseError, match="^deletion_scope_changed$"):
                    pending.result(timeout=5)
        finally:
            event.remove(engine, "after_cursor_execute", hold)
            event.remove(engine, "before_cursor_execute", observe_begin)
        assert notes.read(note.id).snapshot.model_dump() == MIXED
        assert notes.save_receipt(note.id, request)["revision"] == 2
        assert folders.delete(folder["id"], folders.preview(folder["id"])["confirmation"]) == {
            "folder_count": 1,
            "note_count": 1,
        }
        with closing(sqlite3.connect(db_path(tmp_path))) as db:
            assert db.execute("SELECT count(*) FROM save_receipts").fetchone() == (0,)


def test_sqlite_full_keeps_original_revision_and_no_receipt(tmp_path):
    with open_database(tmp_path) as sessions:
        notes = NoteService(sessions)
        note = notes.create("容量探针", EMPTY)
        request = str(uuid4())
        engine = sessions.kw["bind"]

        def constrain(_connection, cursor, sql, *_):
            if sql.startswith("UPDATE notes"):
                pages = cursor.execute("PRAGMA page_count").fetchone()[0]
                assert cursor.execute(f"PRAGMA max_page_count={pages}").fetchone() == (pages,)

        event.listen(engine, "before_cursor_execute", constrain)
        try:
            snapshot = {
                "version": 1,
                "document": {
                    "type": "doc",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "文" * 100_000}],
                        }
                    ],
                },
            }
            with pytest.raises(DatabaseError, match="^database_full$"):
                notes.save(note.id, request, 1, snapshot)
        finally:
            event.remove(engine, "before_cursor_execute", constrain)
        assert notes.read(note.id) == note
        assert notes.save_receipt(note.id, request)["revision"] is None
