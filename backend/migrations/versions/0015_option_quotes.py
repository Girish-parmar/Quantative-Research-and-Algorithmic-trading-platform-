"""Option quotes of each day, with implied volatility and delta."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "option_quote_days",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("underlying_id", sa.Uuid, nullable=False),
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("quoted_at", TIME, nullable=False),
        sa.Column("available_at", TIME, nullable=False),
        sa.Column("underlying_price", sa.Numeric, nullable=False),
        sa.Column("rate", sa.Float, nullable=False),
        sa.Column("dividend_yield", sa.Float, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("implied_volatility", sa.Float, nullable=True),
        sa.Column("problem", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_option_quote_days"),
        sa.UniqueConstraint(
            "underlying_id", "day", "available_at", name="uq_option_quote_days_underlying_id"
        ),
        sa.ForeignKeyConstraint(
            ["underlying_id"], ["instruments.id"], name="fk_option_quote_days_underlying_id"
        ),
    )
    op.create_table(
        "option_quotes",
        sa.Column("day_id", sa.Uuid, nullable=False),
        sa.Column("option_id", sa.Uuid, nullable=False),
        sa.Column("bid", sa.Numeric, nullable=True),
        sa.Column("ask", sa.Numeric, nullable=True),
        sa.Column("implied_volatility", sa.Float, nullable=True),
        sa.Column("delta", sa.Float, nullable=True),
        sa.Column("problem", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("day_id", "option_id", name="pk_option_quotes"),
        sa.ForeignKeyConstraint(["day_id"], ["option_quote_days.id"], name="fk_option_quotes_day_id"),
        sa.ForeignKeyConstraint(["option_id"], ["instruments.id"], name="fk_option_quotes_option_id"),
    )
    op.execute("GRANT SELECT, INSERT ON option_quote_days, option_quotes TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("option_quotes")
    op.drop_table("option_quote_days")
