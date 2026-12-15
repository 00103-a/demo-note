"""Seed isolated real libraries for the installed regressions."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(os.environ.get("AI_NOTES_BACKEND_PYTHON", ROOT / "backend/.venv/Scripts/python.exe"))


def seed_workspace(path: Path) -> None:
    source = """
from pathlib import Path
import sys
from database.engine import open_database
from notes.folders import FolderService
from notes.service import NoteService
def p(text): return {"type": "paragraph", "content": [{"type": "text", "text": text}]}
mixed = {"version": 1, "document": {"type": "doc", "content": [
    p("隔离安装回归样本"),
    {"type": "orderedList", "content": [{"type": "listItem", "content": [p(str(i))]} for i in range(3)]},
    {"type": "codeBlock", "content": [{"type": "text", "text": "问题：安装回归"}]},
]}}
with open_database(Path(sys.argv[1])) as sessions:
    notes = NoteService(sessions)
    folders = FolderService(sessions)
    first = folders.create("学习方法", None)["id"]
    second = folders.create("课程摘记", None)["id"]
    notes.create("主动回忆", mixed, first)
    notes.create("间隔复习", mixed, first)
    notes.create("复习清单：如何把一章课程拆成可独立回答的练习题", mixed, first)
    notes.create("信号与采样", mixed, second)
"""
    subprocess.run([str(PYTHON), "-c", source, str(path)], cwd=ROOT / "backend", check=True,
                   env=dict(os.environ, PYTHONUTF8="1"))
