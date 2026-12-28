"""Checks, every attempt with a strategy, and the days that are kept for its final test."""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "validations",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("version_id", sa.Uuid, sa.ForeignKey("strategy_versions.id"), nullable=False),
        sa.Column("setup", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("progress", sa.Float, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sa.Column("code_version", sa.Text, nullable=False),
        sa.Column("limits_hash", sa.Text, nullable=False),
        sa.Column("request_key", sa.Text, nullable=False),
        sa.Column("asked_by", sa.Uuid, nullable=False),
        sa.Column("asked_at", _TIME, nullable=False),
        sa.Column("told_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.Column("tries", sa.Integer, nullable=False),
        sa.Column("result", sa.Text, nullable=True),
        sa.UniqueConstraint("asked_by", "request_key", name="uq_validations_asked_by"),
    )
    op.create_index("ix_validations_version_id", "validations", ["version_id"])
    op.create_index("ix_validations_state_asked_at", "validations", ["state", "asked_at"])
    op.create_table(
        "trials",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("strategy_id", sa.Uuid, sa.ForeignKey("strategies.id"), nullable=False),
        sa.Column("version_id", sa.Uuid, sa.ForeignKey("strategy_versions.id"), nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("parameters", sa.Text, nullable=False),
        sa.Column("first_day", sa.Date, nullable=False),
        sa.Column("last_day", sa.Date, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("source_id", sa.Uuid, nullable=False),
        sa.Column("code_version", sa.Text, nullable=False),
        sa.Column("begun_at", _TIME, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sa.Column("trades", sa.Integer, nullable=True),
        sa.Column("total_return", sa.Float, nullable=True),
        sa.Column("sharpe", sa.Float, nullable=True),
        sa.Column("returns", sa.Text, nullable=True),
        sa.Column("data_hash", sa.Text, nullable=True),
        sa.UniqueConstraint("strategy_id", "fingerprint", name="uq_trials_strategy_id"),
    )
    op.create_table(
        "holdout_locks",
        sa.Column("strategy_id", sa.Uuid, sa.ForeignKey("strategies.id"), primary_key=True),
        sa.Column("stage", sa.Text, primary_key=True),
        sa.Column("first_day", sa.Date, nullable=False),
        sa.Column("last_day", sa.Date, nullable=False),
        sa.Column("made_at", _TIME, nullable=False),
        sa.Column("used_by", sa.Uuid, sa.ForeignKey("validations.id"), nullable=True),
        sa.Column("rules", sa.Text, nullable=False),
        sa.Column("symbols", sa.Text, nullable=False),
    )
    used = sa.text("stage = 'used'")
    op.create_index("uq_holdout_locks_rules", "holdout_locks", ["rules"], unique=True, postgresql_where=used)
    op.execute("GRANT SELECT, INSERT, UPDATE ON validations TO quantdesk_app")
    # An attempt can get its result, but it cannot be taken away or given to another strategy.
    results = "state, problem, trades, total_return, sharpe, returns, data_hash, code_version"
    op.execute(f"GRANT SELECT, INSERT, UPDATE ({results}) ON trials TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT ON holdout_locks TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("holdout_locks")
    op.drop_table("trials")
    op.drop_table("validations")
