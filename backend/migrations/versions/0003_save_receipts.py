"""Store content-save receipts in the same database as notes."""

import sqlalchemy as sa
from alembic import op

revision = "0003_save_receipts"
down_revision = "0002_folders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "save_receipts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "note_id", sa.String(36), sa.ForeignKey("notes.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("expected_revision", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("acknowledged_at", sa.String(27), nullable=True),
        sa.CheckConstraint("expected_revision >= 1", name="ck_receipt_revision"),
        sa.CheckConstraint("length(digest) = 64", name="ck_receipt_digest"),
    )
    op.create_index("ix_save_receipts_note_id", "save_receipts", ["note_id"])
    op.create_index("ix_save_receipts_acknowledged_at", "save_receipts", ["acknowledged_at"])
