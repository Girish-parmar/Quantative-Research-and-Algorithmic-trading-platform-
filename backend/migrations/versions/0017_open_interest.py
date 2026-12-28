"""Open interest and volume of each option and day, with the put-call ratios of the day."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "open_interest_days",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("underlying_id", sa.Uuid, nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("call_volume", sa.BigInteger, nullable=True),
        sa.Column("put_volume", sa.BigInteger, nullable=True),
        sa.Column("ratio_interest", sa.Float, nullable=True),
        sa.Column("ratio_volume", sa.Float, nullable=True),
        sa.Column("ratio_modified", sa.Float, nullable=True),
        sa.Column("problems", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_open_interest_days"),
        sa.UniqueConstraint(
            "underlying_id", "day", "available_at", name="uq_open_interest_days_underlying_id"
        ),
        sa.ForeignKeyConstraint(
            ["underlying_id"], ["instruments.id"], name="fk_open_interest_days_underlying_id"
        ),
        sa.CheckConstraint("(available_at AT TIME ZONE 'America/New_York')::date > day", name="next_day"),
    )
    op.create_table(
        "open_interest",
        sa.Column("day_id", sa.Uuid, nullable=False),
        sa.Column("option_id", sa.Uuid, nullable=False),
        sa.Column("open_interest", sa.BigInteger, nullable=True),
        sa.Column("volume", sa.BigInteger, nullable=True),
        sa.PrimaryKeyConstraint("day_id", "option_id", name="pk_open_interest"),
        sa.ForeignKeyConstraint(["day_id"], ["open_interest_days.id"], name="fk_open_interest_day_id"),
        sa.ForeignKeyConstraint(["option_id"], ["instruments.id"], name="fk_open_interest_option_id"),
    )
    op.execute("GRANT SELECT, INSERT ON open_interest_days, open_interest TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("open_interest")
    op.drop_table("open_interest_days")
