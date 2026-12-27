"""Each saved change announces its topic, so that open pages can show it."""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

TOPICS = {
    "alerts": ("alerts", "alert_deliveries"),
    "brokers": ("broker_accounts",),
    "building": ("custom_indicators", "parameter_sets", "scans"),
    "data": (
        "history_batches", "history_downloads", "history_files", "instruments", "market_events",
        "open_interest_days", "option_quote_days",
    ),
    "emergency": ("broker_contacts", "emergency_events"),
    "operations": ("backups", "errors", "job_runs"),
    "orders": ("fills", "order_events", "orders"),
    "people": ("user_profiles", "users"),
    "portfolio": (
        "account_values", "ledger_transactions", "portfolio_accounts", "positions", "reconciliations",
    ),
    "prices": ("live_prices",),
    "research": (
        "backtests", "model_runs", "models", "optimizations", "portfolio_plans", "trials", "validations",
    ),
    "risk": ("risk_decisions",),
    "settings": ("settings",),
    "strategies": ("deployments", "strategies", "strategy_actions", "strategy_states", "strategy_versions"),
}  # fmt: skip


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION announce_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_notify('changes', TG_ARGV[0]);
            RETURN NULL;
        END $$
        """
    )
    for topic, tables in TOPICS.items():
        for table in tables:
            op.execute(
                f"CREATE TRIGGER announce AFTER INSERT OR UPDATE OR DELETE ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION announce_change('{topic}')"
            )


def downgrade() -> None:
    for tables in TOPICS.values():
        for table in tables:
            op.execute(f"DROP TRIGGER announce ON {table}")
    op.execute("DROP FUNCTION announce_change()")
