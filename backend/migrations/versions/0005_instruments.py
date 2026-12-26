"""Instruments and their names. Two instruments can never have the same name at the same time."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.execute("CREATE EXTENSION btree_gist")
    op.create_table(
        "instruments",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("exchange", sa.String(20), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("multiplier", sa.Numeric, nullable=False),
        sa.Column("tick_size", sa.Numeric, nullable=False),
        sa.Column("valid_from", TIME, nullable=False),
        sa.Column("valid_to", TIME),
        sa.Column("underlying_id", sa.Uuid),
        sa.Column("expiry", sa.Date),
        sa.Column("strike", sa.Numeric),
        sa.Column("right", sa.String(1)),
        sa.Column("adjusted", sa.Boolean, nullable=False),
        sa.Column("replaces_id", sa.Uuid),
        sa.PrimaryKeyConstraint("id", name="pk_instruments"),
        sa.ForeignKeyConstraint(["underlying_id"], ["instruments.id"], name="fk_instruments_underlying_id"),
        sa.ForeignKeyConstraint(["replaces_id"], ["instruments.id"], name="fk_instruments_replaces_id"),
    )
    op.create_index("ix_instruments_underlying_id", "instruments", ["underlying_id"])
    op.create_table(
        "broker_symbols",
        sa.Column("id", sa.Integer, sa.Identity(always=True), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("symbol", sa.String(40), nullable=False),
        sa.Column("valid_from", TIME, nullable=False),
        sa.Column("valid_to", TIME),
        sa.PrimaryKeyConstraint("id", name="pk_broker_symbols"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_broker_symbols_instrument_id"
        ),
    )
    for name, column in (("symbol", "symbol"), ("instrument", "instrument_id")):
        op.execute(
            f"ALTER TABLE broker_symbols ADD CONSTRAINT ex_broker_symbols_{name} EXCLUDE USING gist "
            f"(source WITH =, {column} WITH =, tstzrange(valid_from, valid_to) WITH &&)"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE ON instruments, broker_symbols TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("broker_symbols")
    op.drop_table("instruments")
    op.execute("DROP EXTENSION btree_gist")
