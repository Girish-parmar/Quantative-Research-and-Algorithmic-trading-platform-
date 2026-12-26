"""Versions of past prices and their files. The app can add rows, but never change or remove one."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "history_batches",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("number", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("timeframe", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("adjustment", sa.Text, nullable=False),
        sa.Column("start_at", TIME, nullable=False),
        sa.Column("end_at", TIME, nullable=False),
        sa.Column("accepted", sa.Boolean, nullable=False),
        sa.Column("accept_reason", sa.Text, nullable=False),
        sa.Column("findings", sa.JSON, nullable=False),
        sa.Column("bar_count", sa.BigInteger, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("created_by", sa.Uuid),
        sa.PrimaryKeyConstraint("id", name="pk_history_batches"),
        sa.UniqueConstraint("number", name="uq_history_batches_number"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_history_batches_instrument_id_instruments"
        ),
    )
    op.create_index("ix_history_batches_instrument_id", "history_batches", ["instrument_id"])
    op.create_table(
        "history_files",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("batch_id", sa.Uuid, nullable=False),
        sa.Column("is_original", sa.Boolean, nullable=False),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_history_files"),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["history_batches.id"], name="fk_history_files_batch_id_history_batches"
        ),
    )
    op.create_index("ix_history_files_batch_id", "history_files", ["batch_id"])
    op.execute("GRANT SELECT, INSERT ON history_batches, history_files TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("history_files")
    op.drop_table("history_batches")
