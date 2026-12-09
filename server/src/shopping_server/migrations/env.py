from alembic import context
from sqlalchemy import create_engine

from shopping_server.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online() -> None:
    # Sync sqlite engine: migrations run before the async engine exists (and from a thread in lifespan).
    engine = create_engine(config.attributes["sqlalchemy_url"])
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run_migrations_online()
