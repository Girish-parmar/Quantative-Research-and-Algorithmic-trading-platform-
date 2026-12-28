"""Orders, every message about them, the trades of the broker, and comparisons with it."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("client_order_id", sa.String(64), nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("strategy_version_id", sa.Uuid, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("trace_id", sa.String(26), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("intent", postgresql.JSONB, nullable=False),
        sa.Column("filled", postgresql.JSONB, nullable=False),
        sa.Column("entry_id", sa.Uuid, nullable=True),
        sa.Column("planned_loss", sa.Numeric, nullable=True),
        sa.Column("broker_order_id", sa.String(100), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.Column("updated_at", _TIME, nullable=False),
        sa.Column("sent_at", _TIME, nullable=True),
        sa.Column("missing_since", _TIME, nullable=True),
        sa.Column("cancel_asked", sa.Boolean, nullable=False),
        sa.Column("cancel_told_at", _TIME, nullable=True),
        sa.Column("approved_by", sa.Uuid, nullable=True),
        sa.PrimaryKeyConstraint("client_order_id", name="pk_orders"),
        sa.ForeignKeyConstraint(["account_id"], ["portfolio_accounts.id"], name="fk_orders_account_id"),
        sa.CheckConstraint("mode = 'paper'", name="ck_orders_only_paper"),
    )
    op.create_index("ix_orders_trace_id", "orders", ["trace_id"])
    op.create_index("ix_orders_account_state", "orders", ["account_id", "state"])
    op.create_index("ix_orders_account_sent_at", "orders", ["account_id", "sent_at"])
    op.create_table(
        "order_events",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("event_id", sa.String(200), nullable=False),
        sa.Column("client_order_id", sa.String(64), nullable=False),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("from_broker", sa.Boolean, nullable=False),
        sa.Column("text", sa.String(500), nullable=False),
        sa.PrimaryKeyConstraint("account_id", "event_id", name="pk_order_events"),
        sa.ForeignKeyConstraint(
            ["client_order_id"], ["orders.client_order_id"], name="fk_order_events_client_order_id"
        ),
    )
    op.create_index("ix_order_events_client_order_id", "order_events", ["client_order_id"])
    op.create_table(
        "fills",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("broker_fill_id", sa.String(100), nullable=False),
        sa.Column("client_order_id", sa.String(64), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("side", sa.String(4), nullable=False),
        sa.Column("quantity", sa.Numeric, nullable=False),
        sa.Column("price", sa.Numeric, nullable=False),
        sa.Column("fees", sa.Numeric, nullable=True),
        sa.Column("filled_at", _TIME, nullable=False),
        sa.Column("in_ledger", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("account_id", "broker_fill_id", name="pk_fills"),
        sa.ForeignKeyConstraint(
            ["client_order_id"], ["orders.client_order_id"], name="fk_fills_client_order_id"
        ),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], name="fk_fills_instrument_id"),
    )
    op.create_index("ix_fills_client_order_id", "fills", ["client_order_id"])
    op.create_table(
        "reconciliations",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("findings", postgresql.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("account_id", "at", "number", name="pk_reconciliations"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_reconciliations_account_id"
        ),
    )
    # The application may add, and change only what can still change. It can delete nothing.
    op.execute("GRANT SELECT, INSERT, UPDATE ON orders TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT ON order_events, reconciliations, fills TO quantdesk_app")
    op.execute("GRANT UPDATE (fees, in_ledger) ON fills TO quantdesk_app")


def downgrade() -> None:
    for table in ("reconciliations", "fills", "order_events", "orders"):
        op.drop_table(table)
