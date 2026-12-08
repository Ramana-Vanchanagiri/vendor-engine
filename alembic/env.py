from alembic import context
from sqlalchemy import create_engine

from vendor_engine.settings import settings
from vendor_engine.storage.models import Base

target_metadata = Base.metadata


def run_migrations_online():
    engine = create_engine(settings.database_url)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
