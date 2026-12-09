from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from shopping_server.auth.deps import CurrentUser, current_user
from shopping_server.config import Settings
from shopping_server.main import create_app
from shopping_server.models import Household, User


@dataclass
class Env:
    app: FastAPI
    hid: str
    uid: str
    hid2: str
    uid2: str


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", sse_ping_seconds=0.2, _env_file=None)


@pytest.fixture
async def env(settings: Settings) -> AsyncIterator[Env]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with app.state.session_factory() as s, s.begin():
            s.add_all([Household(id="h1", name="One"), Household(id="h2", name="Two")])
            await s.flush()
            s.add_all(
                [
                    User(id="u1", email="a@example.com", household_id="h1"),
                    User(id="u2", email="b@example.com", household_id="h2"),
                ]
            )
        yield Env(app, "h1", "u1", "h2", "u2")


@pytest.fixture
def service(env: Env):  # noqa: ANN201
    return env.app.state.list_service


@pytest.fixture
async def client(env: Env) -> AsyncIterator[httpx.AsyncClient]:
    env.app.dependency_overrides[current_user] = lambda: CurrentUser(user_id=env.uid, household_id=env.hid)
    transport = httpx.ASGITransport(app=env.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
