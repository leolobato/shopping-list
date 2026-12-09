import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).parent.parent / "auth"))  # shared auth_helpers

from auth_helpers import ADMIN, BASE, FakeClock, make_client  # noqa: E402

from shopping_server.config import Settings  # noqa: E402
from shopping_server.mailer import MemoryMailer  # noqa: E402
from shopping_server.main import create_app  # noqa: E402


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def mailer() -> MemoryMailer:
    return MemoryMailer()


@pytest.fixture
def mcp_settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", public_base_url=BASE, admin_emails=[ADMIN], _env_file=None)


@pytest.fixture
async def app(mcp_settings: Settings, mailer: MemoryMailer, clock: FakeClock) -> AsyncIterator[FastAPI]:
    application = create_app(mcp_settings, mailer=mailer, clock=clock)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(app) as c:
        yield c
