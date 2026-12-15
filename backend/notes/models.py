"""Table metadata for Alembic and the ORM."""

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class SaveReceipt(Base):
    __tablename__ = "save_receipts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    note_id: Mapped[str] = mapped_column(String(36), ForeignKey("notes.id", ondelete="CASCADE"))
    expected_revision: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64))
    acknowledged_at: Mapped[str | None] = mapped_column(String(27))


class Folder(Base):
    __tablename__ = "folders"
    __table_args__ = (
        CheckConstraint("length(id) = 36", name="ck_folder_id"),
        CheckConstraint("length(trim(name)) BETWEEN 1 AND 200", name="ck_folder_name"),
        CheckConstraint(
            "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
            name="ck_folder_timestamps",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    parent_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("folders.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[str] = mapped_column(String(27))
    updated_at: Mapped[str] = mapped_column(String(27))


class Note(Base):
    __tablename__ = "notes"
    __table_args__ = (
        CheckConstraint("length(id) = 36", name="ck_note_id"),
        CheckConstraint("length(trim(title)) BETWEEN 1 AND 200", name="ck_note_title"),
        CheckConstraint(
            "json_valid(content) AND json_type(content) = 'object'", name="ck_note_json"
        ),
        CheckConstraint("content_schema_version >= 1", name="ck_note_schema_version"),
        CheckConstraint("typeof(revision) = 'integer' AND revision >= 1", name="ck_note_revision"),
        CheckConstraint(
            "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
            name="ck_note_timestamps",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[dict] = mapped_column(JSON)
    content_schema_version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(27))
    updated_at: Mapped[str] = mapped_column(String(27))
    folder_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("folders.id", ondelete="CASCADE")
    )
