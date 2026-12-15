"""Alembic entry point. The application owns the connection and transaction."""

from alembic import context

from notes.models import Base

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=Base.metadata, transactional_ddl=True)
with context.begin_transaction():
    context.run_migrations()
