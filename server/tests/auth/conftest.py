from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from auth_helpers import ADMIN, BASE, FakeClock, make_client
from fastapi import FastAPI

from shopping_server.config import Settings
from shopping_server.mailer import MemoryMailer
from shopping_server.main import create_app


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def mailer() -> MemoryMailer:
    return MemoryMailer()


@pytest.fixture
def auth_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        public_base_url=BASE,
        admin_emails=[ADMIN.upper()],
        apple_team_id="TEAM123456",
        app_bundle_id="com.example.ShoppingList",
        _env_file=None,
    )


@pytest.fixture
async def app(auth_settings: Settings, mailer: MemoryMailer, clock: FakeClock) -> AsyncIterator[FastAPI]:
    application = create_app(auth_settings, mailer=mailer, clock=clock)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(app) as c:
        yield c
