"""SQLite queries for the folder adjacency list and deletion scope."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from database.errors import DatabaseError
from notes.models import Folder, Note


def get_folder(session: Session, folder_id: str) -> Folder:
    folder = session.get(Folder, folder_id)
    if folder is None:
        raise DatabaseError("folder_not_found")
    return folder


def descendant_ids(folder_id: str):
    scope = select(Folder.id).where(Folder.id == folder_id).cte(recursive=True)
    # UNION deduplicates IDs and terminates even for a malformed existing cycle.
    return scope.union(select(Folder.id).join(scope, Folder.parent_id == scope.c.id))


def subtree(session: Session, folder_id: str) -> list[Folder]:
    scope = descendant_ids(folder_id)
    return list(session.scalars(select(Folder).join(scope, Folder.id == scope.c.id)))


def sibling_exists(session: Session, parent_id: str | None, name: str, excluded: str) -> bool:
    return (
        session.scalar(
            select(Folder.id).where(
                Folder.parent_id == parent_id, Folder.name == name, Folder.id != excluded
            )
        )
        is not None
    )


def notes_in_subtree(session: Session, folder_id: str):
    scope = descendant_ids(folder_id)
    return session.execute(
        select(Note.id, Note.folder_id, Note.title, Note.revision, Note.updated_at)
        .join(scope, Note.folder_id == scope.c.id)
        .order_by(Note.id)
    ).all()


def delete_tree(session: Session, folder_id: str) -> None:
    session.execute(delete(Folder).where(Folder.id == folder_id))
