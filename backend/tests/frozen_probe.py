"""Test-only frozen probe. It is built separately from the shipped sidecar."""

import json
import sqlite3
import sys
from pathlib import Path

from database.engine import open_database
from database.errors import DatabaseError
from notes.service import NoteService

SAMPLE = {
    "version": 1,
    "document": {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": "合成 Frozen 😀"}]}],
    },
}
EMPTY = {"version": 1, "document": {"type": "doc", "content": [{"type": "paragraph"}]}}


def main() -> None:
    root = Path(sys.argv[1])
    assert root.is_absolute() and not root.exists()
    with open_database(root) as sessions:
        service = NoteService(sessions)
        created = service.create("冻结测试", EMPTY)
        updated = service.update(created.id, created.revision, SAMPLE)
        try:
            service.update(created.id, created.revision, EMPTY)
        except DatabaseError as error:
            assert error.code == "revision_conflict"
        else:
            raise AssertionError("stale revision was accepted")
        assert updated.revision == 2
    with open_database(root) as sessions:
        assert NoteService(sessions).read(created.id).snapshot.model_dump() == SAMPLE
    print(
        json.dumps(
            {
                "connected": True,
                "persisted_revision": 2,
                "schema_version": 1,
                "sqlite": sqlite3.sqlite_version,
                "stale_write_rejected": True,
            }
        )
    )


if __name__ == "__main__":
    main()
