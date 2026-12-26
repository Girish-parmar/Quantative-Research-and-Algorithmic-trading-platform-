"""Market events. The app can add versions, but never change or remove one."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "market_events",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("key", sa.Uuid, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("instrument_id", sa.Uuid),
        sa.Column("starts_at", TIME, nullable=False),
        sa.Column("ends_at", TIME),
        sa.Column("available_at", TIME, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("cancelled", sa.Boolean, nullable=False),
        sa.Column("recorded_at", TIME, nullable=False),
        sa.Column("recorded_by", sa.Uuid),
        sa.PrimaryKeyConstraint("id", name="pk_market_events"),
        sa.UniqueConstraint("key", "version", name="uq_market_events_key"),
        sa.ForeignKeyConstraint(
            ["instrument_id"], ["instruments.id"], name="fk_market_events_instrument_id_instruments"
        ),
    )
    op.create_index("ix_market_events_instrument_id", "market_events", ["instrument_id"])
    op.execute("GRANT SELECT, INSERT ON market_events TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("market_events")
