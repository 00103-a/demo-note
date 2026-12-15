"""Durable proof for an idempotent conditional content update."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from database.errors import DatabaseError
from notes import repository
from notes.models import SaveReceipt
from notes.schemas import Snapshot


def fingerprint(snapshot: Snapshot) -> str:
    encoded = json.dumps(
        snapshot.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def apply(
    session: Session, note_id: str, request_id: str, revision: int, snapshot: Snapshot, now: str
):
    digest = fingerprint(snapshot)
    previous = session.get(SaveReceipt, request_id)
    if previous:
        if (note_id, revision, digest) != (
            previous.note_id,
            previous.expected_revision,
            previous.digest,
        ):
            raise DatabaseError("save_request_conflict")
        return True
    if repository.update_content(session, note_id, revision, snapshot, now) != 1:
        missing = repository.get(session, note_id) is None
        raise DatabaseError("note_not_found" if missing else "revision_conflict")
    session.add(
        SaveReceipt(id=request_id, note_id=note_id, expected_revision=revision, digest=digest)
    )
    return False


def acknowledge(session: Session, note_id: str, request_id: str, now: str) -> None:
    receipt = session.get(SaveReceipt, request_id)
    if receipt and receipt.note_id == note_id and receipt.acknowledged_at is None:
        receipt.acknowledged_at = now
    deadline = (
        (datetime.now(UTC) - timedelta(days=30))
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )
    expired = (
        select(SaveReceipt.id)
        .where(SaveReceipt.acknowledged_at < deadline)
        .order_by(SaveReceipt.acknowledged_at)
        .limit(256)
    )
    session.execute(delete(SaveReceipt).where(SaveReceipt.id.in_(expired)))
