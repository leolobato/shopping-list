import sqlite3

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine as sync_engine
from sqlalchemy import text

from shopping_server.config import Settings
from shopping_server.db import create_engine, sync_url
from shopping_server.migrate import upgrade_to_head
from shopping_server.models import Base

TABLES = {
    "households", "users", "invites", "login_tokens", "sessions", "oauth_clients",
    "oauth_codes", "oauth_refresh_tokens", "oauth_requests", "groups", "items", "ops",
}  # fmt: skip


def test_migration_creates_all_tables_and_matches_models(tmp_path):
    db = tmp_path / "nested" / "shopping.db"
    upgrade_to_head(db)
    upgrade_to_head(db)  # idempotent
    conn = sqlite3.connect(db)
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    conn.close()
    assert TABLES <= names
    engine = sync_engine(sync_url(db))
    with engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), Base.metadata)
    assert diff == []


async def test_pragmas_applied(tmp_path):
    db = Settings(data_dir=tmp_path, _env_file=None).db_path
    upgrade_to_head(db)
    engine = create_engine(db)
    async with engine.connect() as c:
        assert (await c.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
        assert (await c.execute(text("PRAGMA foreign_keys"))).scalar() == 1
        assert (await c.execute(text("PRAGMA busy_timeout"))).scalar() == 5000
    await engine.dispose()
