"""Accounts, the ledger and positions. The ledger can only grow, and the database checks that it balances."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)
_TABLES = ("portfolio_accounts", "ledger_transactions", "ledger_entries", "account_values", "positions")
_BALANCE = """
CREATE FUNCTION ledger_must_balance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM ledger_entries WHERE transaction_id = NEW.transaction_id
        GROUP BY currency HAVING sum(amount) <> 0
    ) THEN
        RAISE EXCEPTION 'the two sides of ledger transaction % are not equal', NEW.transaction_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$
"""
_CHECK = """
CREATE CONSTRAINT TRIGGER ledger_entries_balance AFTER INSERT OR UPDATE ON ledger_entries
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger_must_balance()
"""


def upgrade() -> None:
    op.create_table(
        "portfolio_accounts",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("created_by", sa.Uuid, nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_portfolio_accounts"),
        sa.UniqueConstraint("name", name="uq_portfolio_accounts_name"),
    )
    op.create_table(
        "ledger_transactions",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("reference", sa.String(200), nullable=False),
        sa.Column("same", sa.String(500), nullable=False),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("recorded_at", _TIME, nullable=False),
        sa.Column("trace_id", sa.String(26), nullable=False),
        sa.Column("strategy_version_id", sa.Uuid, nullable=True),
        sa.Column("entry_id", sa.Uuid, nullable=True),
        sa.Column("purpose", sa.String(40), nullable=False),
        sa.Column("order_id", sa.String(100), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("recorded_by", sa.Uuid, nullable=True),
        sa.Column("instrument_id", sa.Uuid, nullable=True),
        sa.Column("quantity", sa.Numeric, nullable=True),
        sa.Column("price", sa.Numeric, nullable=True),
        sa.Column("fees_known", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ledger_transactions"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_ledger_transactions_account_id"
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_ledger_transactions_instrument_id"
        ),
        sa.UniqueConstraint("account_id", "number", name="uq_ledger_transactions_account_id"),
        sa.UniqueConstraint("reference", "account_id", name="uq_ledger_transactions_reference"),
    )
    op.create_index("ix_ledger_transactions_trace_id", "ledger_transactions", ["trace_id"])
    op.create_table(
        "ledger_entries",
        sa.Column("transaction_id", sa.Uuid, nullable=False),
        sa.Column("place", sa.Integer, nullable=False),
        sa.Column("book", sa.String(20), nullable=False),
        sa.Column("amount", sa.Numeric, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=True),
        sa.Column("strategy_version_id", sa.Uuid, nullable=True),
        sa.Column("quantity", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("transaction_id", "place", name="pk_ledger_entries"),
        sa.ForeignKeyConstraint(
            ["transaction_id"], ["ledger_transactions.id"], name="fk_ledger_entries_transaction_id"
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_ledger_entries_instrument_id"
        ),
    )
    op.execute(_BALANCE)
    op.execute(_CHECK)
    op.create_table(
        "account_values",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("equity", sa.Numeric, nullable=False),
        sa.Column("cash", sa.Numeric, nullable=False),
        sa.Column("deposits", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("account_id", "at", name="pk_account_values"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_account_values_account_id"
        ),
    )
    op.create_table(
        "positions",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("strategy_version_id", sa.Uuid, nullable=False),
        sa.Column("quantity", sa.Numeric, nullable=False),
        sa.Column("cost", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("account_id", "instrument_id", "strategy_version_id", name="pk_positions"),
        sa.ForeignKeyConstraint(["account_id"], ["portfolio_accounts.id"], name="fk_positions_account_id"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], name="fk_positions_instrument_id"),
    )
    for table in _TABLES:
        op.execute(f"GRANT SELECT, INSERT ON {table} TO quantdesk_app")
    # Positions are only a copy of the ledger and can be worked out again.
    op.execute("GRANT UPDATE, DELETE ON positions TO quantdesk_app")


def downgrade() -> None:
    for table in ("positions", "account_values", "ledger_entries"):
        op.drop_table(table)
    op.execute("DROP FUNCTION ledger_must_balance()")
    op.drop_table("ledger_transactions")
    op.drop_table("portfolio_accounts")
