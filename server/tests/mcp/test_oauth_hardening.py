"""H1 (consent page identity), H2 (dynamic client registration abuse), OAuth email validation, client secrets."""

import base64
import json
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from auth_helpers import ADMIN, BASE, admin_with_household, make_client, parse_email
from oauth_helpers import (
    REDIRECT,
    consent,
    csrf_of,
    exchange_code,
    login_with_code,
    mcp_rpc,
    pkce,
    query,
    register,
    start_authorize,
)
from sqlalchemy import select

from shopping_server.auth.tokens import hash_token
from shopping_server.db import sync_url
from shopping_server.migrate import alembic_config
from shopping_server.models import OAuthClient, OAuthRequest

# ---------------------------------------------------------------------------- H2: registration


async def test_registration_body_is_capped(http):
    r = await http.post(
        "/register",
        json={
            "redirect_uris": [REDIRECT],
            "client_name": "x",
            "token_endpoint_auth_method": "none",
            "jwks": {"k": "A" * 20_000},
        },
    )
    assert r.status_code == 413


async def test_registration_stores_only_needed_fields(app, http):
    client = await register(
        http,
        auth_method="client_secret_post",
        client_name="N" * 500,
        logo_uri="https://evil.example/logo.png",
        jwks={"keys": ["x" * 1000]},
        software_id="s" * 1000,
    )
    async with app.state.session_factory() as s:
        row = await s.get(OAuthClient, client["client_id"])
    record = json.loads(row.client_info_json)
    assert set(record) == {
        "client_id",
        "client_id_issued_at",
        "client_name",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
        "client_secret_hash",
    }
    assert len(record["client_name"]) == 200 and row.client_name == record["client_name"]
    assert record["client_secret_hash"] == hash_token(client["client_secret"])
    assert client["client_secret"] not in row.client_info_json


async def test_registration_redirect_uri_limits(http):
    many = [f"https://example.com/cb{i}" for i in range(11)]
    r = await http.post("/register", json={"redirect_uris": many, "token_endpoint_auth_method": "none"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    long = ["https://example.com/" + "a" * 2000]
    r = await http.post("/register", json={"redirect_uris": long, "token_endpoint_auth_method": "none"})
    assert r.status_code == 400
    assert (
        await http.post("/register", json={"redirect_uris": many[:10], "token_endpoint_auth_method": "none"})
    ).status_code == 201


async def test_registration_is_rate_limited_per_ip(app, clock):
    async with make_client(app, ip="203.0.113.5") as a, make_client(app, ip="203.0.113.6") as b:
        for _ in range(10):
            await register(a)
        r = await a.post("/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"})
        assert r.status_code == 429
        await register(b)
        clock.advance(hours=1, seconds=1)
        await register(a)


async def test_total_clients_are_capped(app, http):
    app.state.settings.max_oauth_clients = 3
    async with make_client(app, ip="203.0.113.7") as c:
        for _ in range(3):
            await register(c)
        r = await c.post("/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"})
    assert r.status_code == 400 and "temporarily unavailable" in r.json()["error_description"]


async def test_authorize_is_rate_limited_per_ip(app, http):
    client = await register(http)
    async with make_client(app, ip="203.0.113.8") as c:
        for _ in range(60):
            assert (await start_authorize(c, client, pkce().challenge)).status_code == 302
        assert (await start_authorize(c, client, pkce().challenge)).status_code == 429
    assert (await start_authorize(http, client, pkce().challenge)).status_code == 302


async def test_maintenance_purges_idle_clients_and_expired_requests(app, http, mailer, clock):
    await admin_with_household(http, mailer)
    idle = await register(http)
    used = await register(http)
    pending = await register(http)
    # `used` gets a grant; `pending` has a live /authorize request when the purge runs.
    p = pkce()
    login_url = (await start_authorize(http, used, p.challenge)).headers["location"]
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, login_url, ADMIN))
    assert (await exchange_code(http, used, query(back)["code"], p.verifier)).status_code == 200
    await start_authorize(http, idle, pkce().challenge)  # abandoned

    clock.advance(hours=25)
    await start_authorize(http, pending, pkce().challenge)
    await app.state.run_maintenance()
    async with app.state.session_factory() as s:
        ids = set((await s.scalars(select(OAuthClient.client_id))).all())
        requests = (await s.scalars(select(OAuthRequest))).all()
    assert ids == {used["client_id"], pending["client_id"]}
    assert [r.client_id for r in requests] == [pending["client_id"]]


# ---------------------------------------------------------------------------- client secrets


async def test_confidential_client_basic_auth_against_hashed_secret(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http, auth_method="client_secret_basic")
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge)).headers["location"]
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, login_url, ADMIN))
    form = {
        "grant_type": "authorization_code",
        "client_id": client["client_id"],
        "code": query(back)["code"],
        "code_verifier": p.verifier,
        "redirect_uri": REDIRECT,
    }

    def basic(secret: str) -> dict[str, str]:
        raw = f"{client['client_id']}:{secret}".encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}

    assert (await http.post("/token", data=form, headers=basic("wrong"))).status_code == 401
    # The stored hash itself is not a valid secret.
    assert (await http.post("/token", data=form, headers=basic(hash_token(client["client_secret"])))).status_code == 401
    r = await http.post("/token", data=form, headers=basic(client["client_secret"]))
    assert r.status_code == 200, r.text


def test_migration_hashes_existing_client_secrets(tmp_path: Path):
    db = tmp_path / "old.db"
    config = alembic_config(db)
    command.upgrade(config, "0002")
    info = {
        "client_id": "c1",
        "client_name": "Old",
        "redirect_uris": [REDIRECT],
        "token_endpoint_auth_method": "client_secret_post",
        "client_secret": "s3cret",
        "jwks": {"big": "x" * 1000},
    }
    engine = sa.create_engine(sync_url(db))
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO oauth_clients (client_id, client_name, redirect_uris_json, client_info_json, created_at) "
                "VALUES ('c1', 'Old', :uris, :info, '2026-01-01 00:00:00')"
            ),
            {"uris": json.dumps([REDIRECT]), "info": json.dumps(info)},
        )
    command.upgrade(config, "head")
    with engine.begin() as conn:
        stored = json.loads(conn.execute(sa.text("SELECT client_info_json FROM oauth_clients")).scalar_one())
    engine.dispose()
    assert "client_secret" not in stored and "jwks" not in stored
    assert stored["client_secret_hash"] == hash_token("s3cret")


# ---------------------------------------------------------------------------- H1: consent identity, email validation


async def test_consent_shows_unverified_app_and_redirect_host(app, http, mailer):
    await admin_with_household(http, mailer, name="Casa")
    client = await register(http, ["https://attacker.example/cb"], client_name="Shopping List " + "x" * 200)
    login_url = (
        await start_authorize(http, client, pkce().challenge, redirect_uri="https://attacker.example/cb")
    ).headers["location"]
    async with make_client(app) as browser:
        page = await browser.get(login_url)
        assert "Unverified app" in page.text and "attacker.example" in page.text
        consent_url = await login_with_code(browser, mailer, login_url, ADMIN)
        page = await browser.get(consent_url)
    assert "Unverified app" in page.text
    assert '<strong class="host">attacker.example</strong>' in page.text
    assert "Shopping List xxx" in page.text and "x" * 60 not in page.text
    assert "…" in page.text


async def test_oauth_form_uses_the_same_email_validator(app, http, mailer):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        page = await browser.get(login_url)
        req = query(login_url)["req"]
        for bad in ["x <victim@corp.com>", "a@evil.com, victim@corp.com", "victim@corp.com,attacker@evil.com"]:
            r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": bad})
            assert r.status_code == 400 and "single valid email" in r.text
    assert mailer.sent == []


async def test_attacker_cannot_finish_with_victims_link(app, http, mailer):
    """probe3: an attacker's client, the victim's email, the victim clicks the link in their own browser."""
    await admin_with_household(http, mailer, name="Victim Home")
    client = await register(http, ["https://attacker.example/cb"], client_name="Shopping List")
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge, redirect_uri="https://attacker.example/cb")).headers[
        "location"
    ]
    async with make_client(app, ip="203.0.113.9") as attacker:
        page = await attacker.get(login_url)
        req = query(login_url)["req"]
        await attacker.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": ADMIN})
    link = parse_email(mailer, ADMIN).link_url.removeprefix(BASE)
    async with make_client(app, ip="198.51.100.7") as victim:
        page = await victim.get(link)
        assert page.status_code == 403 and "started in a different browser" in page.text
        assert "Ignore the email" in page.text
        r = await victim.post(link, data={"csrf": "x"})
        assert r.status_code == 403 and "location" not in r.headers
    async with app.state.session_factory() as s:
        row = await s.scalar(select(OAuthRequest))
        assert row.user_id is None


async def test_mcp_body_limit(http):
    r = await mcp_rpc(http, None, "tools/list", {"pad": "x" * (1024 * 1024 + 1)})
    assert r.status_code == 413
