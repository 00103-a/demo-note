"""Verify both migration fixes across the installed Tauri and Sidecar boundary."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest
from playwright.sync_api import expect, sync_playwright

from test_database_install import OUT, launch


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("backup", "本地数据库需要人工恢复"),
        ("schema", "本地数据库版本或表结构不兼容"),
    ],
)
def test_installed_rejects_migration_hazards_without_writing(tmp_path, fault, message):
    profile = tmp_path / "合成 资料"
    live = profile / "data/notes.sqlite3"
    with sync_playwright() as playwright:
        with launch(playwright, profile, tmp_path / "webview-seed") as (_, page, _, _):
            page.locator(".status-indicator[data-phase=ready]").wait_for(timeout=15000)
        with closing(sqlite3.connect(live)) as db, db:
            identifier = "00000000-0000-4000-8000-000000000001"
            date = "2026-12-13T00:00:00.000000Z"
            body = json.dumps({"type": "doc", "content": [{"type": "paragraph"}]})
            db.execute("INSERT INTO notes(id,title,content,content_schema_version,revision,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (identifier, "合成", body, 1, 1, date, date))
            if fault == "schema":
                ddl = db.execute("SELECT sql FROM sqlite_schema WHERE name='notes'").fetchone()[0]
                original = "typeof(revision) = 'integer' AND revision >= 1"
                assert original in ddl
                db.execute("PRAGMA writable_schema=ON")
                db.execute("UPDATE sqlite_schema SET sql=? WHERE name='notes'", (ddl.replace(original, "1=1"),))
                db.execute("PRAGMA schema_version=99")
        if fault == "backup":
            backups = profile / "backups"
            backups.mkdir()
            backup = backups / ("a" * 32 + ".sqlite3")
            with closing(sqlite3.connect(backup)) as db, db:
                db.execute("CREATE TABLE alembic_version(version_num TEXT)")
                db.execute("INSERT INTO alembic_version VALUES ('unknown')")
            (backups / "migration-state.json").write_text(json.dumps({
                "format": 1, "phase": "pending", "backup": backup.name, "revision": ["0001_notes"],
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(), "size_bytes": backup.stat().st_size,
            }), encoding="utf-8")
        before = live.read_bytes()
        with launch(playwright, profile, tmp_path / "webview-failure") as (_, page, _, _):
            page.locator(".status-indicator[data-phase=failed]").wait_for(timeout=20000)
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_count(0)
            expect(page.get_by_role("button", name="新建笔记")).to_be_disabled()
            page.get_by_role("button", name="系统诊断").click()
            expect(page.get_by_role("dialog")).to_contain_text(message)
            page.screenshot(path=OUT / f"windows-r1-{fault}.png")
        assert live.read_bytes() == before
        with closing(sqlite3.connect(live.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("SELECT id, revision, content FROM notes").fetchall() == [(identifier, 1, body)]
