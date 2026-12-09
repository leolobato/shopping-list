"""Helpers shared by the auth/household tests (fixtures live in conftest.py)."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI

from shopping_server.mailer import MemoryMailer

BASE = "https://list.example.com"
ADMIN = "admin@example.com"


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@dataclass
class Emailed:
    code: str
    link_token: str
    link_url: str


def make_client(app: FastAPI, ip: str = "10.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 12345))
    return httpx.AsyncClient(transport=transport, base_url=BASE)


def parse_email(mailer: MemoryMailer, to: str | None = None) -> Emailed:
    message = [m for m in mailer.sent if to is None or m.to == to][-1]
    code = re.search(r"^(\d{6})$", message.text, re.M)
    link = re.search(r"(https://\S+/(?:auth|oauth|connect)/link/(\S+))", message.text)
    assert code and link, message.text
    return Emailed(code=code.group(1), link_token=link.group(2), link_url=link.group(1))


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def sign_in(http: httpx.AsyncClient, mailer: MemoryMailer, email: str, invite_code: str | None = None) -> dict:
    body: dict[str, str] = {"email": email}
    if invite_code:
        body["invite_code"] = invite_code
    r = await http.post("/api/auth/start", json=body)
    assert r.status_code == 202, r.text
    mail = parse_email(mailer, email.strip().lower())
    r = await http.post("/api/auth/verify", json={"email": email, "code": mail.code})
    assert r.status_code == 200, r.text
    return r.json()


async def admin_with_household(http: httpx.AsyncClient, mailer: MemoryMailer, name: str = "Home") -> dict:
    """Signs the admin in and creates a household. Returns the verify body plus `household`."""
    login = await sign_in(http, mailer, ADMIN)
    r = await http.post("/api/households", json={"name": name}, headers=bearer(login["token"]))
    assert r.status_code == 201, r.text
    login["household"] = r.json()
    return login


async def member_via_invite(http: httpx.AsyncClient, mailer: MemoryMailer, admin_token: str, email: str) -> dict:
    invite = (await http.post("/api/household/invites", headers=bearer(admin_token))).json()
    return await sign_in(http, mailer, email, invite_code=invite["code"])
