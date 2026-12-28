"""Emergency levels and how to reach each broker. The history can only grow."""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "emergency_events",
        sa.Column("number", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("person", sa.Uuid, nullable=True),
        sa.Column("level", sa.Integer, nullable=True),
        sa.Column("text", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("number", name="pk_emergency_events"),
        sa.UniqueConstraint("id", name="uq_emergency_events_id"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_emergency_events_account_id"
        ),
        sa.CheckConstraint("level BETWEEN 0 AND 4", name="ck_emergency_events_level"),
        # Only a person, through the application, leads back to normal.
        sa.CheckConstraint(
            "level <> 0 OR (person IS NOT NULL AND source = 'app')", name="ck_emergency_events_normal"
        ),
    )
    op.create_index("ix_emergency_events_account_id", "emergency_events", ["account_id"])
    op.create_table(
        "broker_contacts",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("phone", sa.String(100), nullable=False),
        sa.Column("website", sa.String(300), nullable=False),
        sa.PrimaryKeyConstraint("account_id", name="pk_broker_contacts"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_broker_contacts_account_id"
        ),
    )
    op.execute("GRANT SELECT, INSERT ON emergency_events TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON broker_contacts TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("broker_contacts")
    op.drop_table("emergency_events")
