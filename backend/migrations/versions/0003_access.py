"""People, sessions, stored secrets and the audit trail."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("password_hash", sa.String(200)),
        sa.Column("code_secret", sa.LargeBinary),
        sa.Column("last_code_step", sa.BigInteger, nullable=False),
        sa.Column("failed_tries", sa.Integer, nullable=False),
        sa.Column("locked_until", TIME),
        sa.Column("invitation_hash", sa.String(64)),
        sa.Column("invitation_expires_at", TIME),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("invitation_hash", name="uq_users_invitation_hash"),
    )
    op.create_index("uq_users_name", "users", [sa.text("lower(name)")], unique=True)
    op.create_index(
        "uq_users_owner", "users", ["role"], unique=True, postgresql_where=sa.text("role = 'owner'")
    )
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("user_id", sa.Uuid, nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("last_seen_at", TIME, nullable=False),
        sa.Column("confirmed_at", TIME, nullable=False),
        sa.Column("ended_at", TIME),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_sessions_user_id"),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])
    op.create_table(
        "stored_secrets",
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("secret", sa.LargeBinary, nullable=False),
        sa.Column("saved_by", sa.Uuid, nullable=False),
        sa.Column("saved_at", TIME, nullable=False),
        sa.PrimaryKeyConstraint("label", name="pk_stored_secrets"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("at", TIME, nullable=False),
        sa.Column("user_id", sa.Uuid),
        sa.Column("action", sa.String(200), nullable=False),
        sa.Column("outcome", sa.String(50), nullable=False),
        sa.Column("trace_id", sa.String(26)),
        sa.Column("address", sa.String(50)),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON users TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON sessions, stored_secrets TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT ON audit_events TO quantdesk_app")


def downgrade() -> None:
    for table in ("audit_events", "stored_secrets", "sessions", "users"):
        op.drop_table(table)
