"""Live prices, and the bars that are built from them."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "live_bars",
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("timeframe", sa.Text, nullable=False),
        sa.Column("start_at", TIME, nullable=False),
        sa.Column("end_at", TIME, nullable=False),
        sa.Column("available_at", TIME, nullable=False),
        *(sa.Column(name, sa.Numeric, nullable=False) for name in ("open", "high", "low", "close", "volume")),
        sa.PrimaryKeyConstraint("instrument_id", "timeframe", "start_at", name="pk_live_bars"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_live_bars_instrument_id_instruments"
        ),
    )
    op.create_table(
        "live_prices",
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        *(sa.Column(name, sa.Numeric) for name in ("bid", "ask", "bid_size", "ask_size", "last")),
        *(sa.Column(name, TIME) for name in ("priced_at", "received_at", "gap_since")),
        sa.PrimaryKeyConstraint("instrument_id", name="pk_live_prices"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_live_prices_instrument_id_instruments"
        ),
    )
    op.execute("GRANT SELECT, INSERT ON live_bars TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON live_prices TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("live_prices")
    op.drop_table("live_bars")
