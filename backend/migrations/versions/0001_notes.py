"""Persist the minimal notes model."""

import sqlalchemy as sa
from alembic import op

revision = "0001_notes"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notes",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("content_schema_version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(27), nullable=False),
        sa.Column("updated_at", sa.String(27), nullable=False),
        sa.CheckConstraint("length(id) = 36", name="ck_note_id"),
        sa.CheckConstraint("length(trim(title)) BETWEEN 1 AND 200", name="ck_note_title"),
        sa.CheckConstraint(
            "json_valid(content) AND json_type(content) = 'object'", name="ck_note_json"
        ),
        sa.CheckConstraint("content_schema_version >= 1", name="ck_note_schema_version"),
        sa.CheckConstraint(
            "typeof(revision) = 'integer' AND revision >= 1", name="ck_note_revision"
        ),
        sa.CheckConstraint(
            "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
            name="ck_note_timestamps",
        ),
    )
