"""Our own fills, to compare the expected slippage with the real one."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

NUMBERS = ("quantity", "price", "bid", "ask", "daily_volume", "daily_volatility")


def upgrade() -> None:
    op.create_table(
        "slippage_fills",
        sa.Column("fill_id", sa.Text, nullable=False),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("side", sa.Text, nullable=False),
        *(sa.Column(name, sa.Numeric, nullable=False) for name in NUMBERS),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("fill_id", "mode", name="pk_slippage_fills"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_slippage_fills_instrument_id_instruments"
        ),
    )
    op.execute("GRANT SELECT, INSERT ON slippage_fills TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("slippage_fills")
