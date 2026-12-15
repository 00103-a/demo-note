"""Add folder adjacency and attach existing notes to the root."""

import sqlalchemy as sa
from alembic import op

revision = "0002_folders"
down_revision = "0001_notes"
branch_labels = depends_on = None


def upgrade() -> None:
    op.create_table(
        "folders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("parent_id", sa.String(36), sa.ForeignKey("folders.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("created_at", sa.String(27), nullable=False),
        sa.Column("updated_at", sa.String(27), nullable=False),
        sa.CheckConstraint("length(id) = 36", name="ck_folder_id"),
        sa.CheckConstraint("length(trim(name)) BETWEEN 1 AND 200", name="ck_folder_name"),
        sa.CheckConstraint(
            "length(created_at) = 27 AND length(updated_at) = 27 AND updated_at >= created_at",
            name="ck_folder_timestamps",
        ),
    )
    op.create_index("ix_folders_parent_id", "folders", ["parent_id"])
    op.create_index(
        "uq_folders_sibling_name",
        "folders",
        ["parent_id", "name"],
        unique=True,
        sqlite_where=sa.text("parent_id IS NOT NULL"),
    )
    op.create_index(
        "uq_folders_root_name",
        "folders",
        ["name"],
        unique=True,
        sqlite_where=sa.text("parent_id IS NULL"),
    )
    # SQLite permits a nullable inline REFERENCES column on a populated table.
    op.execute(
        "ALTER TABLE notes ADD COLUMN folder_id VARCHAR(36) REFERENCES folders(id) ON DELETE CASCADE"
    )
    op.create_index("ix_notes_folder_id", "notes", ["folder_id"])
