"""Strategies, their versions, states and steps. Nothing here can be changed or deleted by the application."""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)
_TABLES = ("strategies", "strategy_versions", "strategy_states", "strategy_actions")


def upgrade() -> None:
    op.create_table(
        "strategies",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_strategies"),
        sa.UniqueConstraint("name", name="uq_strategies_name"),
    )
    op.create_table(
        "strategy_versions",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("strategy_id", sa.Uuid, nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("instrument_ids", sa.Text, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_by", sa.Uuid, nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_strategy_versions"),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"], name="fk_strategy_versions_strategy_id"),
        sa.UniqueConstraint("strategy_id", "number", name="uq_strategy_versions_strategy_id"),
    )
    op.create_table(
        "strategy_states",
        sa.Column("version_id", sa.Uuid, nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("changed_by", sa.Uuid, nullable=False),
        sa.Column("changed_at", _TIME, nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("evidence_id", sa.Uuid, nullable=True),
        sa.PrimaryKeyConstraint("version_id", "number", name="pk_strategy_states"),
        sa.ForeignKeyConstraint(
            ["version_id"], ["strategy_versions.id"], name="fk_strategy_states_version_id"
        ),
    )
    op.create_table(
        "strategy_actions",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("version_id", sa.Uuid, nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("step_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("set_id", sa.String(40), nullable=False),
        sa.Column("instrument_id", sa.Uuid, nullable=False),
        sa.Column("entry_id", sa.Uuid, nullable=True),
        sa.Column("adjustment_id", sa.String(40), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("bar_time", _TIME, nullable=True),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("details", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_strategy_actions"),
        sa.ForeignKeyConstraint(
            ["version_id"], ["strategy_versions.id"], name="fk_strategy_actions_version_id"
        ),
        sa.UniqueConstraint(
            "version_id", "account_id", "mode", "step_key", name="uq_strategy_actions_version_id"
        ),
    )
    for table in _TABLES:
        op.execute(f"GRANT SELECT, INSERT ON {table} TO quantdesk_app")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
