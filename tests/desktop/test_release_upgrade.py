"""Upgrade real historical user data with the installed R1 and V0.1 hosts."""

import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from test_database_install import OUT, ROOT, launch
from test_library_install import button

LEGACY = Path(os.environ.get(
    "AI_NOTES_LEGACY_EXE", ROOT / "artifacts/v01-07-r1/install-release-final/ai-notes.exe"
))


def rows(database):
    with closing(sqlite3.connect(database)) as db:
        return (
            db.execute("SELECT version_num FROM alembic_version").fetchone()[0],
            db.execute("SELECT * FROM folders ORDER BY id").fetchall(),
            db.execute("SELECT * FROM notes ORDER BY id").fetchall(),
        )


def test_upgrade_real_r1_and_save_without_external_services(tmp_path):
    profile = tmp_path / "学习 资料 old-to-new"
    database = profile / "data/notes.sqlite3"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "旧 WebView", application=LEGACY) as (_, page, _, _):
            button(page, "新建文件夹").click()
            page.get_by_label("名称").fill("迁移原目录")
            button(page, "确认").click()
            button(page, "管理 迁移原目录").click()
            page.get_by_role("menuitem", name="新建笔记", exact=True).click()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("历史安装版实际保存")
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
        original = rows(database)
        assert original[0] == "0002_folders" and len(original[1]) == len(original[2]) == 1
        no_proxy = {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
                    "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}
        with launch(pw, profile, tmp_path / "新 WebView", environment=no_proxy) as (_, page, _, _):
            editor = page.get_by_role("textbox", name="笔记正文")
            expect(editor).to_have_text("历史安装版实际保存")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
            assert rows(database) == ("0003_save_receipts", *original[1:])
            (backup,) = list((profile / "backups").glob("*.sqlite3"))
            assert rows(backup) == original
            external = []
            page.on("request", lambda request: external.append(request.url)
                    if request.url.startswith(("http://", "https://")) and
                    not request.url.startswith(("http://ipc.localhost", "http://tauri.localhost")) else None)
            editor.fill("应用在外部代理不可达时继续保存")
            expect(page.locator(".editor-session")).to_contain_text("修订 3", timeout=9000)
            expect(page.locator(".editor-session")).to_contain_text("已保存")
            assert not external
        version, folders, notes = rows(database)
        assert version == "0003_save_receipts" and folders == original[1]
        assert notes[0][0] == original[2][0][0] and notes[0][-1] == original[2][0][-1]
        assert "应用在外部代理不可达时继续保存" in json.dumps(json.loads(notes[0][2]), ensure_ascii=False)
        (OUT / "historical-upgrade-evidence.json").write_text(json.dumps({
            "previous": original[0], "upgraded": version, "old_and_backup_identical": True,
            "real_old_host": True, "external_proxy_unreachable": True, "page_external_requests": len(external),
        }), encoding="utf-8")


def test_reinstall_and_default_uninstall_keep_separate_profile(tmp_path):
    profile = tmp_path / "卸载保留 数据"
    database = profile / "data/notes.sqlite3"
    with sync_playwright() as pw:
        with launch(pw, profile, tmp_path / "before-uninstall") as (_, page, _, _):
            button(page, "新建笔记").click()
            editor = page.get_by_role("textbox", name="笔记正文")
            editor.fill("卸载前确认的合成正文")
            editor.press("Control+s")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
        previous = rows(database)
        stage = OUT.name
        installer = OUT / f"AI Notes {stage.upper()} x64-setup.exe"
        subprocess.run([
            "pwsh.exe", "-NoProfile", "-File", str(ROOT / "scripts/install_v01_05.ps1"),
            "-Installer", str(installer), "-EvidenceStage", stage,
            "-Slot", "install-release-rehearsal", "-RehearseUninstall",
            "-RehearseProfile", str(database), "-RehearsalRoot", str(tmp_path),
        ], cwd=ROOT, check=True, timeout=100)
        assert rows(database) == previous
        evidence = json.loads((OUT / "uninstall-evidence.json").read_text(encoding="utf-8-sig"))
        assert evidence["reinstall_and_uninstall_preserved_isolated_profile"]
        reinstalled = Path(evidence["install_path"]) / "ai-notes.exe"
        with launch(pw, profile, tmp_path / "after-reinstall", application=reinstalled) as (_, page, _, _):
            expect(page.get_by_role("textbox", name="笔记正文")).to_have_text("卸载前确认的合成正文")
            expect(page.locator(".editor-session")).to_contain_text("修订 2")
