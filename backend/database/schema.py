"""Compare SQLite's required table structure and the CHECK expressions we ship."""

import re
import sqlite3

from sqlalchemy import CheckConstraint
from sqlalchemy.dialects.sqlite import dialect

from database.errors import DatabaseError
from notes.models import Folder, Note

# Frozen contract for the original migration. Future revisions add their own
# recovery contracts so an older backup does not have to match the live ORM.
HISTORICAL_NOTES = {
    "0001_notes": (
        {
            "id": "VARCHAR(36)",
            "title": "VARCHAR(200)",
            "content": "JSON",
            "content_schema_version": "INTEGER",
            "revision": "INTEGER",
            "created_at": "VARCHAR(27)",
            "updated_at": "VARCHAR(27)",
        },
        {
            "ck_note_id": "length(id) = 36",
            "ck_note_title": "length(trim(title)) BETWEEN 1 AND 200",
            "ck_note_json": "json_valid(content) AND json_type(content) = 'object'",
            "ck_note_schema_version": "content_schema_version >= 1",
            "ck_note_revision": "typeof(revision) = 'integer' AND revision >= 1",
            "ck_note_timestamps": "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
        },
    ),
}

SQLITE_DIALECT = dialect()
TOKENS = re.compile(
    r"""--[^\r\n]*|/\*.*?\*/|'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]|"""
    r"[A-Za-z_][A-Za-z_0-9]*|[0-9]+|>=|<=|!=|==|<>|[^\s]",
    re.DOTALL,
)


def tokens(sql: str) -> list[str]:
    return [
        item if item[0] in "'\"`[" else item.lower()
        for item in TOKENS.findall(sql)
        if not item.startswith(("--", "/*"))
    ]


def closing_paren(items: list[str], start: int) -> int:
    depth = 0
    for index in range(start, len(items)):
        depth += (items[index] == "(") - (items[index] == ")")
        if depth == 0:
            return index
    raise DatabaseError("database_schema_mismatch")


def normalize(items: list[str]) -> list[str]:
    while items and items[0] == "(" and closing_paren(items, 0) == len(items) - 1:
        items = items[1:-1]
    return items


def check_expressions(sql: str) -> dict[str, list[str]]:
    items = tokens(sql)
    checks = {}
    depth = 0
    for index, item in enumerate(items):
        depth += (item == "(") - (item == ")")
        if depth != 1 or item != "constraint" or items[index + 2 : index + 4] != ["check", "("]:
            continue
        name = items[index + 1]
        if name[0] in "\"'`[":
            name = name[1:-1]
        name = name.lower()
        if name in checks:
            raise DatabaseError("database_schema_mismatch")
        end = closing_paren(items, index + 3)
        checks[name] = normalize(items[index + 4 : end])
    return checks


def verify_table(connection, name, columns, checks, nullable=()):
    table = connection.execute(
        "SELECT sql FROM main.sqlite_schema WHERE type='table' AND name=?", (name,)
    ).fetchone()
    if table is None:
        raise DatabaseError("database_schema_mismatch")
    rows = connection.execute("SELECT * FROM pragma_table_info(?, 'main')", (name,)).fetchall()
    required = {key: (tokens(type_), int(key not in nullable)) for key, type_ in columns.items()}
    actual = {row[1]: (tokens(row[2]), row[3]) for row in rows if row[1] in columns}
    pk = [(row[1], row[5]) for row in rows if row[5]]
    expressions = check_expressions(table[0])
    if (
        actual != required
        or pk != [("id", 1)]
        or any(expressions.get(name) != normalize(tokens(sql)) for name, sql in checks.items())
    ):
        raise DatabaseError("database_schema_mismatch")


def model_contract(model):
    return (
        {col.name: col.type.compile(dialect=SQLITE_DIALECT) for col in model.columns},
        {
            constraint.name: str(constraint.sqltext)
            for constraint in model.constraints
            if isinstance(constraint, CheckConstraint)
        },
    )


def verify_notes(connection: sqlite3.Connection, *, historical_revision: str | None = None) -> None:
    if historical_revision == "0001_notes":
        verify_table(connection, "notes", *HISTORICAL_NOTES["0001_notes"])
        return
    if historical_revision not in (None, "0002_folders", "0003_save_receipts"):
        raise DatabaseError("database_schema_mismatch")
    if historical_revision == "0002_folders":
        columns, checks = HISTORICAL_NOTES["0001_notes"]
        verify_table(
            connection,
            "notes",
            {**columns, "folder_id": "VARCHAR(36)"},
            checks,
            nullable=("folder_id",),
        )
        verify_table(
            connection,
            "folders",
            {
                "id": "VARCHAR(36)",
                "parent_id": "VARCHAR(36)",
                "name": "VARCHAR(200)",
                "created_at": "VARCHAR(27)",
                "updated_at": "VARCHAR(27)",
            },
            {
                "ck_folder_id": "length(id) = 36",
                "ck_folder_name": "length(trim(name)) BETWEEN 1 AND 200",
                "ck_folder_timestamps": "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
            },
            nullable=("parent_id",),
        )
    else:
        verify_table(connection, "notes", *model_contract(Note.__table__), nullable=("folder_id",))
        verify_table(
            connection, "folders", *model_contract(Folder.__table__), nullable=("parent_id",)
        )
    foreign = [("folders", "parent_id", "folders"), ("notes", "folder_id", "folders")]
    if historical_revision != "0002_folders":
        verify_table(
            connection,
            "save_receipts",
            {
                "id": "VARCHAR(36)",
                "note_id": "VARCHAR(36)",
                "expected_revision": "INTEGER",
                "digest": "VARCHAR(64)",
                "acknowledged_at": "VARCHAR(27)",
            },
            {
                "ck_receipt_revision": "expected_revision >= 1",
                "ck_receipt_digest": "length(digest) = 64",
            },
            nullable=("acknowledged_at",),
        )
        foreign.append(("save_receipts", "note_id", "notes"))
        for key in ("note_id", "acknowledged_at"):
            verify_index(connection, "save_receipts", f"ix_save_receipts_{key}", (key,), None)
    for table, column, target in foreign:
        foreign_keys = connection.execute(
            "SELECT * FROM pragma_foreign_key_list(?, 'main')", (table,)
        ).fetchall()
        if foreign_keys != [(0, 0, target, column, "id", "NO ACTION", "CASCADE", "NONE")]:
            raise DatabaseError("database_schema_mismatch")
    for table, index, columns, predicate in (
        ("folders", "ix_folders_parent_id", ("parent_id",), None),
        ("folders", "uq_folders_sibling_name", ("parent_id", "name"), "parent_id IS NOT NULL"),
        ("folders", "uq_folders_root_name", ("name",), "parent_id IS NULL"),
        ("notes", "ix_notes_folder_id", ("folder_id",), None),
    ):
        verify_index(connection, table, index, columns, predicate)
    if connection.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
        raise DatabaseError("database_schema_mismatch")


def verify_index(connection, table, index, columns, predicate):
    partial = int(predicate is not None)
    indexes = connection.execute(
        "SELECT name, [unique], partial FROM pragma_index_list(?, 'main')", (table,)
    ).fetchall()
    fields = connection.execute(
        "SELECT name, coll, [desc] FROM pragma_index_xinfo(?, 'main') WHERE key=1 ORDER BY seqno",
        (index,),
    ).fetchall()
    if (index, partial, partial) not in indexes or fields != [
        (column, "BINARY", 0) for column in columns
    ]:
        raise DatabaseError("database_schema_mismatch")
    if predicate is not None:
        row = connection.execute(
            "SELECT sql FROM main.sqlite_schema WHERE type='index' AND name=?", (index,)
        ).fetchone()
        items = tokens(row[0])
        if "where" not in items or normalize(items[items.index("where") + 1 :]) != tokens(
            predicate
        ):
            raise DatabaseError("database_schema_mismatch")
