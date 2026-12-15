"""SQL operations. The caller owns the transaction boundary."""

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from notes.models import Note
from notes.schemas import Snapshot


def add(session: Session, note: Note) -> None:
    session.add(note)


def get(session: Session, note_id: str) -> Note | None:
    return session.get(Note, note_id)


def get_metadata(session: Session, note_id: str):
    return session.execute(
        select(Note.title, Note.folder_id).where(Note.id == note_id)
    ).one_or_none()


def update_metadata(session, note_id, title, folder_id, timestamp) -> None:
    session.execute(
        update(Note)
        .where(Note.id == note_id)
        .values(title=title, folder_id=folder_id, updated_at=func.max(Note.updated_at, timestamp))
    )


def delete_note(session: Session, note_id: str) -> int:
    return session.execute(delete(Note).where(Note.id == note_id)).rowcount


def update_content(
    session: Session, note_id: str, expected_revision: int, snapshot: Snapshot, timestamp: str
) -> int:
    result = session.execute(
        update(Note)
        .where(Note.id == note_id, Note.revision == expected_revision)
        .values(
            content=snapshot.document,
            content_schema_version=snapshot.version,
            revision=Note.revision + 1,
            updated_at=func.max(Note.updated_at, timestamp),
        )
        .execution_options(synchronize_session=False)
    )
    return result.rowcount
