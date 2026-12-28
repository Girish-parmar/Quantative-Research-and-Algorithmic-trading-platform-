"""The best and worst moment of closed trades."""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trade_excursions",
        sa.Column("trade_id", sa.Uuid, nullable=False),
        sa.Column("last_number", sa.Integer, nullable=False),
        sa.Column("best", sa.Numeric, nullable=False),
        sa.Column("worst", sa.Numeric, nullable=False),
        sa.Column("prices", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("trade_id", "last_number", name="pk_trade_excursions"),
        sa.ForeignKeyConstraint(
            ["trade_id"], ["ledger_transactions.id"], name="fk_trade_excursions_trade_id"
        ),
    )
    op.execute("GRANT SELECT, INSERT ON trade_excursions TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("trade_excursions")
