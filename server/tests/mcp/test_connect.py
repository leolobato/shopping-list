"""`/connect`: email sign-in in the browser, then a personal access token for a headless agent, shown once."""

from typing import Any

import httpx
from auth_helpers import ADMIN, BASE, admin_with_household, bearer, make_client, parse_email, sign_in
from oauth_helpers import MCP_URL, csrf_of, mcp_rpc, query
from sqlalchemy import select

from shopping_server.auth.tokens import hash_token
from shopping_server.models import ConnectRequest, Session


async def start_connect(browser: httpx.AsyncClient, email: str) -> tuple[str, str]:
    """GET /connect → POST /connect/start; returns (req, code-page CSRF token)."""
    page = await browser.get("/connect")
    assert page.status_code == 200 and "Connect an agent" in page.text
    r = await browser.post("/connect/start", data={"csrf": csrf_of(page.text), "email": email})
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    page = await browser.get(location)
    assert page.status_code == 200 and "Check your email" in page.text
    return query(location)["req"], csrf_of(page.text)


async def sign_in_with_code(browser: httpx.AsyncClient, mailer, email: str) -> tuple[str, str]:
    """Through the emailed code; returns (req, name-page CSRF token)."""
    req, csrf = await start_connect(browser, email)
    code = parse_email(mailer, email).code
    r = await browser.post("/connect/code", data={"req": req, "csrf": csrf, "code": code})
    assert r.status_code == 303 and r.headers["location"] == f"/connect?req={req}"
    page = await browser.get(r.headers["location"])
    assert page.status_code == 200 and "Name the agent" in page.text
    return req, csrf_of(page.text)


async def create_token(browser: httpx.AsyncClient, req: str, csrf: str, name: str = "OpenClaw") -> httpx.Response:
    return await browser.post("/connect/token", data={"req": req, "csrf": csrf, "name": name})


def token_of(html: str) -> str:
    start = html.index('id="token">') + len('id="token">')
    return html[start : html.index("</pre>", start)]


async def connect_token(app, mailer, email: str = ADMIN, name: str = "OpenClaw") -> dict[str, Any]:
    async with make_client(app) as browser:
        req, csrf = await sign_in_with_code(browser, mailer, email)
        r = await create_token(browser, req, csrf, name)
        assert r.status_code == 200, r.text
        return {"response": r, "token": token_of(r.text), "req": req, "csrf": csrf}


# ---------------------------------------------------------------------------- happy path


async def test_connect_happy_path(app, http, mailer):
    admin = await admin_with_household(http, mailer, name="Beach House")
    async with make_client(app) as browser:
        req, csrf = await sign_in_with_code(browser, mailer, ADMIN)
        page = await browser.get(f"/connect?req={req}")
        assert "Beach House" in page.text and ADMIN in page.text
        r = await create_token(browser, req, csrf, "  Open   Claw  ")
        assert r.status_code == 200
        token = token_of(r.text)
        assert token.startswith("pat_")
        # Shown once in the POST response: never in a redirect, cookie or URL.
        assert "location" not in r.headers and token not in r.headers.get("set-cookie", "")
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["referrer-policy"] == "no-referrer"
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "script-src 'nonce-" in csp
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert f'<script nonce="{nonce}">' in r.text
        # Household, snippets and the paste-to-agent paragraph.
        assert "Token for Open Claw" in r.text and "Beach House" in r.text
        assert f'url: "{MCP_URL}"' in r.text and 'transport: "streamable-http"' in r.text
        assert f'headers: {{ Authorization: "Bearer {token}" }}' in r.text
        assert f'claude mcp add --transport http shopping {MCP_URL} --header "Authorization: Bearer {token}"' in r.text
        assert f"MCP URL: {MCP_URL}" in r.text
        paragraph = "Save this token securely and use it as a Bearer token for the Shopping List MCP server at"
        assert f"{paragraph} {MCP_URL}" in r.text
        assert 'data-copy="token"' in r.text

        # Reloading (re-POSTing) doesn't show it again.
        again = await create_token(browser, req, csrf)
        assert again.status_code == 404 and token not in again.text
        assert (await browser.get(f"/connect?req={req}")).status_code == 404

    # Usable on /mcp, refused on management routes, listed (and revocable) in the app.
    r = await mcp_rpc(http, token, "tools/list", {})
    assert r.status_code == 200
    assert (await http.get("/api/list", headers=bearer(token))).status_code == 200
    for method, path in [("GET", "/api/tokens"), ("GET", "/api/household"), ("POST", "/api/household/invites")]:
        assert (await http.request(method, path, headers=bearer(token))).status_code == 403
    listed = (await http.get("/api/tokens", headers=bearer(admin["token"]))).json()
    assert [t["name"] for t in listed] == ["Open Claw"]
    assert (await http.delete(f"/api/tokens/{listed[0]['id']}", headers=bearer(admin["token"]))).status_code == 204
    assert (await mcp_rpc(http, token, "tools/list", {})).status_code == 401


async def test_connect_with_emailed_link_in_same_browser(app, http, mailer):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        req, _ = await start_connect(browser, ADMIN)
        mail = parse_email(mailer, ADMIN)
        assert mail.link_url == f"{BASE}/connect/link/{mail.link_token}"
        assert "access token for an agent" in mailer.sent[-1].text
        page = await browser.get(f"/connect/link/{mail.link_token}")
        assert page.status_code == 200 and "Continue connecting an agent?" in page.text
        assert mail.code not in page.text
        r = await browser.post(f"/connect/link/{mail.link_token}", data={"csrf": csrf_of(page.text)})
        assert r.status_code == 303 and r.headers["location"] == f"/connect?req={req}"
        page = await browser.get(r.headers["location"])
        r = await create_token(browser, req, csrf_of(page.text))
        assert r.status_code == 200 and token_of(r.text).startswith("pat_")


async def test_connect_codes_and_links_only_work_for_their_request(app, http, mailer):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        await start_connect(browser, ADMIN)
    mail = parse_email(mailer, ADMIN)
    assert (await http.post("/api/auth/verify", json={"email": ADMIN, "code": mail.code})).status_code == 400
    assert (await http.post("/api/auth/verify", json={"link_token": mail.link_token})).status_code == 400
    assert (await http.get(f"/auth/link/{mail.link_token}")).status_code == 404
    assert (await http.get(f"/oauth/link/{mail.link_token}")).status_code == 404


# ---------------------------------------------------------------------------- CSRF + browser binding


async def test_csrf_is_required(app, http, mailer):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        # No cookie yet / wrong token: nothing is sent.
        assert (await browser.post("/connect/start", data={"csrf": "x", "email": ADMIN})).status_code == 403
        await browser.get("/connect")
        assert (await browser.post("/connect/start", data={"csrf": "x", "email": ADMIN})).status_code == 403
        assert mailer.sent[-1].to == ADMIN and len(mailer.sent) == 1  # only admin_with_household's email

        req, csrf = await start_connect(browser, ADMIN)
        code = parse_email(mailer, ADMIN).code
        assert (await browser.post("/connect/code", data={"req": req, "csrf": "x", "code": code})).status_code == 403
        assert (await browser.post("/connect/resend", data={"req": req, "csrf": "x"})).status_code == 403
        r = await browser.post("/connect/code", data={"req": req, "csrf": csrf, "code": code})
        assert r.status_code == 303
        r = await browser.post("/connect/token", data={"req": req, "csrf": "x", "name": "Agent"})
        assert r.status_code == 403 and "pat_" not in r.text
        async with app.state.session_factory() as s:
            assert (await s.scalars(select(Session).where(Session.kind == "pat"))).all() == []


async def test_another_browser_cannot_continue_or_finish(app, http, mailer):
    await admin_with_household(http, mailer)
    async with make_client(app) as laptop, make_client(app) as attacker:
        req, csrf = await start_connect(laptop, ADMIN)
        mail = parse_email(mailer, ADMIN)

        # The other browser gets its own cookie and CSRF tokens, but the request never moves to it.
        page = await attacker.get(f"/connect?req={req}")
        assert page.status_code == 403 and "different browser" in page.text
        await attacker.get("/connect")
        theirs = attacker.cookies["connect_browser"]
        their_csrf = hash_token(f"csrf:{theirs}:connect:{req}")
        r = await attacker.post("/connect/code", data={"req": req, "csrf": their_csrf, "code": mail.code})
        assert r.status_code == 403
        r = await attacker.post("/connect/token", data={"req": req, "csrf": their_csrf, "name": "Evil"})
        assert r.status_code == 403 and "pat_" not in r.text

        # The emailed link opened elsewhere explains where to type the code, without showing it or burning the link.
        page = await attacker.get(f"/connect/link/{mail.link_token}")
        assert page.status_code == 403
        assert "started in a different browser. Go back to that window and type the code" in page.text
        assert mail.code not in page.text and 'name="csrf"' not in page.text
        link_csrf = hash_token(f"csrf:{theirs}:connect-link:{mail.link_token}")
        r = await attacker.post(f"/connect/link/{mail.link_token}", data={"csrf": link_csrf})
        assert r.status_code == 403 and "location" not in r.headers
        async with app.state.session_factory() as s:
            assert (await s.get(ConnectRequest, req)).user_id is None

        # The starting browser still finishes (its code still works).
        r = await laptop.post("/connect/code", data={"req": req, "csrf": csrf, "code": mail.code})
        assert r.status_code == 303
        page = await laptop.get(f"/connect?req={req}")
        r = await create_token(laptop, req, csrf_of(page.text))
        assert r.status_code == 200


async def test_send_again_on_connect_page(app, http, mailer, clock):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        req, csrf = await start_connect(browser, ADMIN)
        first = parse_email(mailer, ADMIN)
        r = await browser.post("/connect/resend", data={"req": req, "csrf": csrf})
        assert r.status_code == 429 and "before sending another email" in r.text
        clock.advance(seconds=30)
        r = await browser.post("/connect/resend", data={"req": req, "csrf": csrf})
        assert r.status_code == 303
        assert "We sent a new email" in (await browser.get(r.headers["location"])).text
        second = parse_email(mailer, ADMIN)
        assert (await browser.get(f"/connect/link/{first.link_token}")).status_code == 404
        r = await browser.post("/connect/code", data={"req": req, "csrf": csrf, "code": second.code})
        assert r.status_code == 303


# ---------------------------------------------------------------------------- household, name, limits


async def test_user_without_household_is_told_and_stopped(app, http, mailer):
    await sign_in(http, mailer, "nohome@example.com")
    async with make_client(app) as browser:
        req, csrf = await start_connect(browser, "nohome@example.com")
        code = parse_email(mailer, "nohome@example.com").code
        r = await browser.post("/connect/code", data={"req": req, "csrf": csrf, "code": code})
        page = await browser.get(r.headers["location"])
        assert page.status_code == 403 and "isn&#39;t part of a household" in page.text
        r = await create_token(browser, req, csrf)
        assert r.status_code == 403 and "pat_" not in r.text


async def test_agent_name_is_required_and_bounded(app, http, mailer):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        req, csrf = await sign_in_with_code(browser, mailer, ADMIN)
        assert (await create_token(browser, req, csrf, "   ")).status_code == 400
        r = await create_token(browser, req, csrf, "x" * 61)
        assert r.status_code == 400 and "up to 60 characters" in r.text
        r = await create_token(browser, req, csrf, "x" * 60)
        assert r.status_code == 200


async def test_token_creation_limits(app, http, mailer, clock):
    admin = await admin_with_household(http, mailer)
    for i in range(10):
        r = await http.post("/api/tokens", json={"name": f"t{i}"}, headers=bearer(admin["token"]))
        assert r.status_code == 201
        clock.advance(minutes=1)
    r = await http.post("/api/tokens", json={"name": "t10"}, headers=bearer(admin["token"]))
    assert r.status_code == 429 and "10 access tokens today" in r.json()["detail"]
    assert r.json()["retry_after"] == 24 * 3600 - 10 * 60 and r.headers["retry-after"] == str(r.json()["retry_after"])
    # /connect gets the same answer, and the request stays usable.
    async with make_client(app) as browser:
        req, csrf = await sign_in_with_code(browser, mailer, ADMIN)
        r = await create_token(browser, req, csrf)
        assert r.status_code == 429 and "10 access tokens today" in r.text and "pat_" not in r.text
        clock.advance(hours=23, minutes=51)  # the first token is now older than a day
    async with make_client(app) as browser:
        req, csrf = await sign_in_with_code(browser, mailer, ADMIN)
        assert (await create_token(browser, req, csrf)).status_code == 200

    # At most 25 live tokens (revoked ones don't count).
    for i in range(14):
        clock.advance(hours=3)
        r = await http.post("/api/tokens", json={"name": f"u{i}"}, headers=bearer(admin["token"]))
        assert r.status_code == 201, (i, r.text)
    clock.advance(days=1)
    r = await http.post("/api/tokens", json={"name": "one too many"}, headers=bearer(admin["token"]))
    assert r.status_code == 409 and "25 access tokens" in r.json()["detail"]
    first = (await http.get("/api/tokens", headers=bearer(admin["token"]))).json()[0]
    await http.delete(f"/api/tokens/{first['id']}", headers=bearer(admin["token"]))
    r = await http.post("/api/tokens", json={"name": "replacement"}, headers=bearer(admin["token"]))
    assert r.status_code == 201
