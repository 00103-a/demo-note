"""Folder queries and transaction rules for one local library."""

import hashlib
import hmac
import json
import secrets
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from database.engine import transaction
from database.errors import DatabaseError
from notes.folder_repository import (
    delete_tree,
    get_folder,
    notes_in_subtree,
    sibling_exists,
    subtree,
)
from notes.models import Folder
from notes.service import timestamp

MAX_DEPTH = 64
PREVIEW_KEY = secrets.token_bytes(32)


def name_value(value: str, code: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200 or "\0" in value:
        raise DatabaseError(code)
    return value.strip()


def folder_metadata(folder: Folder) -> dict:
    return {"id": folder.id, "parent_id": folder.parent_id, "name": folder.name}


def ancestors(session: Session, parent_id: str | None, forbidden: str | None) -> int:
    visited = set()
    while parent_id is not None:
        if parent_id == forbidden or parent_id in visited:
            raise DatabaseError("folder_cycle")
        visited.add(parent_id)
        if len(visited) >= MAX_DEPTH:
            raise DatabaseError("folder_depth_exceeded")
        parent_id = get_folder(session, parent_id).parent_id
    return len(visited)


def subtree_height(folders: list[Folder], root: str) -> int:
    children: dict[str | None, list[str]] = {}
    for folder in folders:
        children.setdefault(folder.parent_id, []).append(folder.id)
    pending = [(root, 1)]
    seen = set()
    height = 0
    while pending:
        folder_id, depth = pending.pop()
        if folder_id in seen:
            raise DatabaseError("folder_cycle")
        seen.add(folder_id)
        height = max(height, depth)
        pending.extend((child, depth + 1) for child in children.get(folder_id, ()))
    return height


def validate_name(session: Session, parent_id: str | None, name: str, excluded: str) -> None:
    if sibling_exists(session, parent_id, name, excluded):
        raise DatabaseError("folder_name_conflict")


def deletion_preview(session: Session, folder_id: str) -> dict:
    folders = sorted(subtree(session, folder_id), key=lambda folder: folder.id)
    if not folders:
        raise DatabaseError("folder_not_found")
    subtree_height(folders, folder_id)
    notes = notes_in_subtree(session, folder_id)
    identity = json.dumps(
        [
            folder_id,
            [(folder.id, folder.parent_id, folder.name, folder.updated_at) for folder in folders],
            [tuple(note) for note in notes],
        ],
        separators=(",", ":"),
    ).encode()
    return {
        "folders": [folder_metadata(folder) for folder in folders],
        "notes": [
            {"id": note.id, "folder_id": note.folder_id, "title": note.title} for note in notes
        ],
        "folder_count": len(folders),
        "note_count": len(notes),
        "confirmation": hmac.new(PREVIEW_KEY, identity, hashlib.sha256).hexdigest(),
    }


class FolderService:
    def __init__(self, sessions: sessionmaker[Session]):
        self.sessions = sessions

    def create(self, name: str, parent_id: str | None) -> dict:
        name = name_value(name, "invalid_folder_name")
        with transaction(self.sessions, write=True) as session:
            ancestors(session, parent_id, None)
            identifier = str(uuid4())
            validate_name(session, parent_id, name, identifier)
            now = timestamp()
            folder = Folder(
                id=identifier, name=name, parent_id=parent_id, created_at=now, updated_at=now
            )
            session.add(folder)
            return folder_metadata(folder)

    def patch(self, folder_id: str, changes: dict) -> dict:
        with transaction(self.sessions, write=True) as session:
            folder = get_folder(session, folder_id)
            name = name_value(changes.get("name", folder.name), "invalid_folder_name")
            parent_id = changes.get("parent_id", folder.parent_id)
            if parent_id != folder.parent_id:
                depth = ancestors(session, parent_id, folder_id)
                if depth + subtree_height(subtree(session, folder_id), folder_id) > MAX_DEPTH:
                    raise DatabaseError("folder_depth_exceeded")
            validate_name(session, parent_id, name, folder.id)
            if (folder.name, folder.parent_id) != (name, parent_id):
                folder.name = name
                folder.parent_id = parent_id
                folder.updated_at = max(folder.updated_at, timestamp())
            return folder_metadata(folder)

    def preview(self, folder_id: str) -> dict:
        with transaction(self.sessions) as session:
            return deletion_preview(session, folder_id)

    def delete(self, folder_id: str, confirmation: str) -> dict:
        with transaction(self.sessions, write=True) as session:
            scope = deletion_preview(session, folder_id)
            if not hmac.compare_digest(confirmation, scope["confirmation"]):
                raise DatabaseError("deletion_scope_changed")
            delete_tree(session, folder_id)
            return {"folder_count": scope["folder_count"], "note_count": scope["note_count"]}
