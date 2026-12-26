"""Downloads of past prices, with the point where each one continues."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "history_downloads",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("number", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("timeframe", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("start_at", TIME, nullable=False),
        sa.Column("end_at", TIME, nullable=False),
        sa.Column("done_until", TIME, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("missing", sa.BigInteger, nullable=False),
        sa.Column("refused", sa.BigInteger, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sa.Column("accept_reason", sa.Text, nullable=False),
        sa.Column("next_try_at", TIME, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("created_by", sa.Uuid, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_history_downloads"),
        sa.UniqueConstraint("number", name="uq_history_downloads_number"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_history_downloads_instrument_id_instruments"
        ),
    )
    op.create_index("ix_history_downloads_instrument_id", "history_downloads", ["instrument_id"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON history_downloads TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("history_downloads")
