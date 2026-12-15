import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest
from sqlalchemy import event
from test_database import EMPTY, MIXED, db_path, seed_historical
from test_sidecar import TOKEN, running  # noqa: F401

from database.engine import open_database
from database.errors import DatabaseError
from notes.folders import MAX_DEPTH, FolderService
from notes.service import NoteService


def test_folder_create_rename_move_and_depth(tmp_path):
    with open_database(tmp_path) as sessions:
        folders = FolderService(sessions)
        root = folders.create("  科目  ", None)
        child = folders.create("科目", root["id"])
        assert folders.create("ABC", None) != folders.create("abc", None)
        for parent in (None, root["id"]):
            with pytest.raises(DatabaseError, match="^folder_name_conflict$"):
                folders.create("科目", parent)
        for name in (" ", "x" * 201, "bad\0"):
            with pytest.raises(DatabaseError, match="^invalid_folder_name$"):
                folders.create(name, None)
        with pytest.raises(DatabaseError, match="^folder_not_found$"):
            folders.create("缺少父级", str(uuid4()))
        moved = folders.patch(child["id"], {"name": "新名"})
        assert moved == {"id": child["id"], "name": "新名", "parent_id": root["id"]}
        for target in (root["id"], child["id"]):
            with pytest.raises(DatabaseError, match="^folder_cycle$"):
                folders.patch(root["id"], {"parent_id": target})
        assert folders.patch(child["id"], {"parent_id": None})["parent_id"] is None
        leaf = root["id"]
        for _ in range(MAX_DEPTH - 2):
            leaf = folders.create("深层", leaf)["id"]
        folders.create("合法末层", leaf)
        descendant = folders.create("子树后代", child["id"])
        with pytest.raises(DatabaseError, match="^folder_depth_exceeded$"):
            folders.patch(child["id"], {"parent_id": leaf})
        assert folders.preview(child["id"])["folders"] == sorted(
            [moved | {"parent_id": None}, descendant], key=lambda row: row["id"]
        )


def test_concurrent_folder_moves_are_serialized(tmp_path):
    with open_database(tmp_path) as sessions:
        folders = FolderService(sessions)
        a = folders.create("A", None)["id"]
        b = folders.create("B", None)["id"]
        barrier = Barrier(2)

        def move(pair):
            source, target = pair
            barrier.wait(timeout=5)
            try:
                return folders.patch(source, {"parent_id": target})["parent_id"]
            except DatabaseError as error:
                return error.code

        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(move, [(a, b), (b, a)]))
        assert results.count("folder_cycle") == 1
        with closing(sqlite3.connect(db_path(tmp_path))) as connection:
            assert (
                sum(
                    parent is None
                    for (parent,) in connection.execute("SELECT parent_id FROM folders")
                )
                == 1
            )


def test_recursive_preview_binds_identity_revision_and_rollback(tmp_path):
    with open_database(tmp_path) as sessions:
        folders = FolderService(sessions)
        notes = NoteService(sessions)
        root = folders.create("删除范围", None)["id"]
        child = folders.create("子级", root)["id"]
        elsewhere = notes.create("保留", EMPTY)
        original = notes.create("同名笔记", EMPTY, child)
        preview = folders.preview(root)
        assert (preview["folder_count"], preview["note_count"]) == (2, 1)
        assert {folder["id"] for folder in preview["folders"]} == {root, child}
        assert [note["id"] for note in preview["notes"]] == [original.id]
        notes.patch(original.id, {"folder_id": None})
        new = notes.create("同名笔记", EMPTY, child)
        with pytest.raises(DatabaseError, match="^deletion_scope_changed$"):
            folders.delete(root, preview["confirmation"])
        assert notes.read(original.id).folder_id is None and notes.read(new.id).folder_id == child
        preview = folders.preview(root)
        assert notes.update(new.id, 1, MIXED).revision == 2
        with pytest.raises(DatabaseError, match="^deletion_scope_changed$"):
            folders.delete(root, preview["confirmation"])
        preview = folders.preview(root)
        engine = sessions.kw["bind"]

        def abort(_, __, statement, *args):
            if statement.startswith("DELETE FROM folders"):
                raise RuntimeError("failure after cascade before commit")

        event.listen(engine, "after_cursor_execute", abort)
        try:
            with pytest.raises(RuntimeError, match="failure after cascade"):
                folders.delete(root, preview["confirmation"])
        finally:
            event.remove(engine, "after_cursor_execute", abort)
        assert notes.read(new.id).snapshot.model_dump() == MIXED
        assert folders.preview(root) == preview
        assert folders.delete(root, preview["confirmation"]) == {"folder_count": 2, "note_count": 1}
        for action in (lambda: notes.read(new.id), lambda: notes.update(new.id, 2, EMPTY)):
            with pytest.raises(DatabaseError, match="^note_not_found$"):
                action()
    with closing(sqlite3.connect(db_path(tmp_path))) as connection:
        assert {row[0] for row in connection.execute("SELECT id FROM notes")} == {
            original.id,
            elsewhere.id,
        }
        assert connection.execute("SELECT id FROM folders").fetchall() == []


def test_formal_migration_preserves_all_columns_and_retains_backup(tmp_path):
    original = seed_historical(tmp_path)
    with closing(sqlite3.connect(db_path(tmp_path))) as connection:
        previous = connection.execute("SELECT * FROM notes").fetchone()
    with open_database(tmp_path) as sessions:
        assert NoteService(sessions).read(original.id) == original
    (backup,) = (tmp_path / "backups").glob("*.sqlite3")
    with (
        closing(sqlite3.connect(backup)) as source,
        closing(sqlite3.connect(db_path(tmp_path))) as live,
    ):
        assert source.execute("SELECT * FROM notes").fetchone() == previous
        assert source.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0001_notes",
        )
        assert live.execute("SELECT * FROM notes").fetchone() == (*previous, None)
        assert live.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0003_save_receipts",
        )


@pytest.mark.parametrize(
    "drift",
    [
        "DROP INDEX uq_folders_sibling_name",
        "DROP INDEX ix_notes_folder_id",
        "DROP INDEX uq_folders_root_name; CREATE UNIQUE INDEX uq_folders_root_name ON folders(name) WHERE parent_id IS NOT NULL",
        "DROP INDEX uq_folders_root_name; CREATE UNIQUE INDEX uq_folders_root_name ON folders(name COLLATE NOCASE) WHERE parent_id IS NULL",
        "PRAGMA writable_schema=ON; UPDATE sqlite_schema SET sql=replace(sql, 'ON DELETE CASCADE', 'ON DELETE SET NULL') WHERE name='notes'; PRAGMA schema_version=99",
    ],
)
def test_folder_schema_drift_rejected_without_writes(tmp_path, drift):
    with open_database(tmp_path):
        pass
    file = db_path(tmp_path)
    with closing(sqlite3.connect(file)) as db:
        db.executescript(drift)
    before = file.read_bytes()
    with pytest.raises(DatabaseError, match="^database_schema_mismatch$"), open_database(tmp_path):
        pytest.fail("schema drift became ready")
    assert file.read_bytes() == before


def test_workspace_http_auth_and_committed_body(running, tmp_path):  # noqa: F811
    _, port = running
    opener = build_opener(ProxyHandler({}))

    def call(method, path, body=None, token=TOKEN):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(
            f"http://127.0.0.1:{port}/api/{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response) if response.status != 204 else None
        except HTTPError as error:
            return error.code, json.load(error)

    dummy = str(uuid4())
    for method, resource in [
        ("GET", "navigation"),
        ("POST", "folders"),
        ("PATCH", f"folders/{dummy}"),
        ("GET", f"folders/{dummy}/deletion-preview"),
        ("POST", f"folders/{dummy}/delete"),
        ("POST", "notes"),
        ("GET", f"notes/{dummy}"),
        ("PATCH", f"notes/{dummy}"),
        ("PUT", f"notes/{dummy}/content"),
        ("GET", f"notes/{dummy}/saves/{dummy}"),
        ("POST", f"notes/{dummy}/saves/{dummy}/ack"),
        ("DELETE", f"notes/{dummy}"),
    ]:
        assert call(method, resource, token=None) == (401, {"code": "authentication_required"})
    assert call("PATCH", "notes/not-a-uuid", {"title": "synthetic"}) == (
        422,
        {"code": "invalid_request"},
    )
    code, folder = call("POST", "folders", {"name": "合成分类"})
    assert code == 201
    code, first = call("POST", "notes", {"folder_id": folder["id"]})
    assert code == 201 and first["title"] == "未命名笔记" and first["snapshot"] == EMPTY
    path = f"notes/{first['id']}"
    code, changed = call("PATCH", path, {"title": "保存后核对"})
    assert code == 200 and changed["folder_id"] == folder["id"]
    assert call("PATCH", path, {"folder_id": None})[1]["folder_id"] is None
    _, nav = call("GET", "navigation")
    assert nav["notes"] == [{"id": first["id"], "title": "保存后核对", "folder_id": None}]
    assert (
        call("PUT", path + "/content", {"expected_revision": 1, "snapshot": MIXED})[1]["revision"]
        == 2
    )
    assert call("PUT", path + "/content", {"expected_revision": 1, "snapshot": EMPTY}) == (
        409,
        {"code": "revision_conflict"},
    )
    with closing(sqlite3.connect(db_path(tmp_path / "临时 数据"))) as independent:
        title, revision, body = independent.execute(
            "SELECT title, revision, content FROM notes"
        ).fetchone()
        assert (title, revision, json.loads(body)) == ("保存后核对", 2, MIXED["document"])
    assert call("GET", path)[1]["snapshot"] == MIXED
    receipt_url = f"{path}/saves/{dummy}"
    payload = {"expected_revision": 2, "request_id": dummy, "snapshot": EMPTY}
    assert call("PUT", path + "/content", payload) == (
        200,
        {
            "id": first["id"],
            "request_id": dummy,
            "revision": 3,
            "current_revision": 3,
            "replayed": False,
        },
    )
    assert call("PUT", path + "/content", payload)[1]["replayed"] is True
    assert call("GET", receipt_url)[1]["revision"] == 3
    assert call("POST", receipt_url + "/ack") == (204, None)
    assert call("GET", path)[1]["snapshot"] == EMPTY
    assert call("DELETE", path) == (204, None)
    assert call("GET", path) == (404, {"code": "note_not_found"})
    assert call("PUT", path + "/content", {"expected_revision": 2, "snapshot": EMPTY}) == (
        404,
        {"code": "note_not_found"},
    )
