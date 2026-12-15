"""Minimal transactional note operations shared by future API callers."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, TimeoutError
from sqlalchemy.orm import Session, sessionmaker

from database.engine import database_error, transaction
from database.errors import DatabaseError
from notes import receipts, repository
from notes.folder_repository import get_folder
from notes.models import Folder, Note, SaveReceipt
from notes.schemas import Snapshot


@dataclass(frozen=True)
class NoteRecord:
    id: str
    title: str
    snapshot: Snapshot
    revision: int
    created_at: str
    updated_at: str
    folder_id: str | None


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def validated_snapshot(value: object) -> Snapshot:
    try:
        return Snapshot.model_validate(value)
    except ValidationError as error:
        raise DatabaseError("invalid_document") from error


def record(note: Note | None) -> NoteRecord:
    if note is None:
        raise DatabaseError("note_not_found")
    snapshot = validated_snapshot(
        {"version": note.content_schema_version, "document": note.content}
    )
    return NoteRecord(
        note.id,
        note.title,
        snapshot,
        note.revision,
        note.created_at,
        note.updated_at,
        note.folder_id,
    )


class NoteService:
    def __init__(self, sessions: sessionmaker[Session]):
        self.sessions = sessions

    def create(self, title: str, document: object, folder_id: str | None = None) -> NoteRecord:
        from notes.folders import name_value

        title = name_value(title, "invalid_title")
        snapshot = validated_snapshot(document)
        now = timestamp()
        note = Note(
            id=str(uuid4()),
            title=title.strip(),
            content=snapshot.document,
            content_schema_version=snapshot.version,
            revision=1,
            created_at=now,
            updated_at=now,
            folder_id=folder_id,
        )
        with transaction(self.sessions, write=True) as session:
            if folder_id is not None:
                get_folder(session, folder_id)
            repository.add(session, note)
        return record(note)

    def navigation(self) -> dict:
        with transaction(self.sessions) as session:
            folders = (
                session.execute(
                    select(Folder.id, Folder.parent_id, Folder.name).order_by(
                        Folder.name, Folder.id
                    )
                )
                .mappings()
                .all()
            )
            notes = (
                session.execute(
                    select(Note.id, Note.folder_id, Note.title).order_by(Note.title, Note.id)
                )
                .mappings()
                .all()
            )
            return {
                "folders": [dict(row) for row in folders],
                "notes": [dict(row) for row in notes],
            }

    def patch(self, note_id: str, changes: dict) -> dict:
        from notes.folders import name_value

        with transaction(self.sessions, write=True) as session:
            note = repository.get_metadata(session, note_id)
            if note is None:
                raise DatabaseError("note_not_found")
            folder_id = changes.get("folder_id", note.folder_id)
            title = name_value(changes.get("title", note.title), "invalid_title")
            if folder_id is not None and folder_id != note.folder_id:
                get_folder(session, folder_id)
            if (title, folder_id) != (note.title, note.folder_id):
                repository.update_metadata(session, note_id, title, folder_id, timestamp())
            return {"id": note_id, "title": title, "folder_id": folder_id}

    def delete(self, note_id: str) -> None:
        with transaction(self.sessions, write=True) as session:
            if repository.delete_note(session, note_id) != 1:
                raise DatabaseError("note_not_found")

    def read(self, note_id: str) -> NoteRecord:
        try:
            with self.sessions() as session:
                return record(repository.get(session, note_id))
        except DBAPIError as error:
            raise database_error(error) from error
        except TimeoutError as error:
            raise DatabaseError("database_busy") from error

    def save(self, note_id: str, request_id: str, revision: int, document: object) -> dict:
        if type(revision) is not int or not 1 <= revision < 2**63 - 1:
            raise DatabaseError("invalid_revision")
        snapshot = validated_snapshot(document)
        with transaction(self.sessions, write=True) as session:
            replayed = receipts.apply(session, note_id, request_id, revision, snapshot, timestamp())
            current_revision = session.scalar(select(Note.revision).where(Note.id == note_id))
            return {
                "id": note_id,
                "request_id": request_id,
                "revision": revision + 1,
                "current_revision": current_revision,
                "replayed": replayed,
            }

    def save_receipt(self, note_id: str, request_id: str) -> dict:
        with transaction(self.sessions) as session:
            current = session.scalar(select(Note.revision).where(Note.id == note_id))
            if current is None:
                raise DatabaseError("note_not_found")
            item = session.get(SaveReceipt, request_id)
            if item and item.note_id != note_id:
                raise DatabaseError("save_request_conflict")
            return {
                "id": note_id,
                "request_id": request_id,
                "current_revision": current,
                "revision": item.expected_revision + 1 if item else None,
            }

    def acknowledge_save(self, note_id: str, request_id: str) -> None:
        with transaction(self.sessions, write=True) as session:
            receipts.acknowledge(session, note_id, request_id, timestamp())

    def update(self, note_id: str, expected_revision: int, document: object) -> NoteRecord:
        if type(expected_revision) is not int or not 1 <= expected_revision < 2**63 - 1:
            raise DatabaseError("invalid_revision")
        snapshot = validated_snapshot(document)
        try:
            with self.sessions.begin() as session:
                changed = repository.update_content(
                    session, note_id, expected_revision, snapshot, timestamp()
                )
                note = repository.get(session, note_id)
                if changed != 1:
                    raise DatabaseError("note_not_found" if note is None else "revision_conflict")
                return record(note)
        except DBAPIError as error:
            raise database_error(error) from error
        except TimeoutError as error:
            raise DatabaseError("database_busy") from error
