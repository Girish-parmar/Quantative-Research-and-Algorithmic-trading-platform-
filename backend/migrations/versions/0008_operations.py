"""Heartbeats, grouped errors, daily jobs and backups."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "process_heartbeats",
        sa.Column("process", sa.String(50), nullable=False),
        sa.Column("code_version", sa.String(50), nullable=False),
        sa.Column("last_beat_at", TIME, nullable=False),
        sa.Column("alerted_at", TIME),
        sa.PrimaryKeyConstraint("process", name="pk_process_heartbeats"),
    )
    op.create_table(
        "errors",
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("place", sa.String(200), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("count", sa.BigInteger, nullable=False),
        sa.Column("first_seen", TIME, nullable=False),
        sa.Column("last_seen", TIME, nullable=False),
        sa.Column("alerted_at", TIME, nullable=False),
        sa.Column("trace_id", sa.String(26)),
        sa.PrimaryKeyConstraint("fingerprint", name="pk_errors"),
    )
    op.create_index("ix_errors_last_seen", "errors", ["last_seen"])
    op.create_table(
        "job_runs",
        sa.Column("job", sa.String(50), nullable=False),
        sa.Column("due_at", TIME, nullable=False),
        sa.PrimaryKeyConstraint("job", name="pk_job_runs"),
    )
    op.create_table(
        "backups",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("file", sa.String(100), nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("rows", sa.BigInteger, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("removed_at", TIME),
        sa.PrimaryKeyConstraint("id", name="pk_backups"),
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON process_heartbeats, errors, job_runs, backups TO quantdesk_app"
    )


def downgrade() -> None:
    for table in ("backups", "job_runs", "errors", "process_heartbeats"):
        op.drop_table(table)
