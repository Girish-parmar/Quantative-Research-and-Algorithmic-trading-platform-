"""Runs database changes. Tests pass their own database; otherwise the application settings are used."""

import os

from alembic import context
from sqlalchemy import create_engine

from quantdesk.core.config import settings_from_environment
from quantdesk.core.database import database_url, metadata

database = context.config.attributes.get("database") or settings_from_environment(os.environ).database
engine = create_engine(database_url(database), hide_parameters=True)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
