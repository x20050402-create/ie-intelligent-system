import logging

from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import database_url

logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")

if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
