from pathlib import Path

from alembic import command
from alembic.config import Config

from shopping_server.db import sync_url

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def alembic_config(db_path: Path) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["sqlalchemy_url"] = sync_url(db_path)
    return config


def upgrade_to_head(db_path: Path) -> None:
    """Blocking: call from sync code or via asyncio.to_thread."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(db_path), "head")
