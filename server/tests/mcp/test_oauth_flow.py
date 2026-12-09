import re

import httpx
import httpx2
from auth_helpers import ADMIN, BASE, admin_with_household, bearer, make_client, parse_email, sign_in
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from oauth_helpers import (
    MCP_URL,
    REDIRECT,
    call_tool,
    consent,
    create_pat,
    csrf_of,
    exchange_code,
    login_with_code,
    mcp_rpc,
    oauth_tokens,
    pkce,
    query,
    refresh,
    register,
    start_authorize,
    text_of,
)
from sqlalchemy import select

from shopping_server.auth.tokens import hash_token
from shopping_server.config import Settings
from shopping_server.main import create_app
from shopping_server.models import OAuthClient, Session

RESOURCE_METADATA = f"{BASE}/.well-known/oauth-protected-resource/mcp"


# ---------------------------------------------------------------------------- metadata + 401


async def test_authorization_server_metadata(http):
    r = await http.get("/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    meta = r.json()
    assert meta["issuer"] == BASE
    assert meta["authorization_endpoint"] == f"{BASE}/authorize"
    assert meta["token_endpoint"] == f"{BASE}/token"
    assert meta["registration_endpoint"] == f"{BASE}/register"
    assert meta["revocation_endpoint"] == f"{BASE}/revoke"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert "none" in meta["token_endpoint_auth_methods_supported"]
    assert meta["authorization_response_iss_parameter_supported"] is True
    assert set(meta["grant_types_supported"]) == {"authorization_code", "refresh_token"}


async def test_protected_resource_metadata_at_both_paths(http):
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        r = await http.get(path)
        assert r.status_code == 200, path
        assert r.json()["resource"] == MCP_URL
        assert r.json()["authorization_servers"] == [BASE]


async def test_mcp_without_token_is_401_with_resource_metadata(http):
    r = await mcp_rpc(http, None, "tools/list", {})
    assert r.status_code == 401
    header = r.headers["www-authenticate"]
    assert header.startswith("Bearer ")
    assert f'resource_metadata="{RESOURCE_METADATA}"' in header
    r = await mcp_rpc(http, "not-a-token", "tools/list", {})
    assert r.status_code == 401


# ---------------------------------------------------------------------------- full flow


async def test_full_flow_dcr_login_consent_token_mcp_refresh(app, http, mailer):
    await admin_with_household(http, mailer, name="Casa")
    client = await register(http)
    assert client["token_endpoint_auth_method"] == "none" and "client_secret" not in client

    p = pkce()
    r = await start_authorize(http, client, p.challenge, state="xyz")
    assert r.status_code == 302
    login_url = r.headers["location"]
    assert login_url.startswith(f"{BASE}/oauth/login?req=")

    async with make_client(app) as browser:
        page = await browser.get(login_url)
        assert "Connect an app" in page.text and "Unverified app" in page.text
        assert "<strong>Claude</strong>" in page.text and "claude.ai" in page.text
        cookie = page.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" in cookie
        consent_url = await login_with_code(browser, mailer, login_url, ADMIN)
        assert "/oauth/link/" in parse_email(mailer, ADMIN).link_url
        page = await browser.get(consent_url)
        assert "Allow access to Casa's shopping list?" in page.text
        assert "Unverified app" in page.text and "<strong>Claude</strong>" in page.text
        assert '<strong class="host">claude.ai</strong>' in page.text
        back = await consent(browser, consent_url)

    assert back.startswith(REDIRECT + "?")
    params = query(back)
    meta = (await http.get("/.well-known/oauth-authorization-server")).json()
    assert params["state"] == "xyz"
    assert params["iss"] == meta["issuer"]

    r = await exchange_code(http, client, params["code"], p.verifier)
    assert r.status_code == 200, r.text
    tokens = r.json()
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600
    assert tokens["refresh_token"]

    # The code is single-use.
    r = await exchange_code(http, client, params["code"], p.verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    # MCP through the SDK's own Streamable HTTP client.
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {tokens['access_token']}"}
    ) as hc:
        async with Client(streamable_http_client(MCP_URL, http_client=hc)) as mcp_client:
            await mcp_client.call_tool("add_items", {"items": [{"text": "Milk"}]})
            listed = await mcp_client.call_tool("get_list", {})
    assert listed.is_error is False
    assert listed.content[0].text == "Root:\n- [ ] Milk"

    # The grant shows up as a connection in the app, with the client's name.
    login = await sign_in(http, mailer, ADMIN)
    connections = (await http.get("/api/connections", headers=bearer(login["token"]))).json()
    assert [(c["client_name"], c["client_id"]) for c in connections] == [("Claude", client["client_id"])]

    # Refresh rotates both tokens; the old access token stops working.
    r = await refresh(http, client, tokens["refresh_token"])
    assert r.status_code == 200, r.text
    rotated = r.json()
    assert rotated["access_token"] != tokens["access_token"]
    assert rotated["refresh_token"] != tokens["refresh_token"]
    assert (await mcp_rpc(http, tokens["access_token"], "tools/list", {})).status_code == 401
    assert "Milk" in text_of(await call_tool(http, rotated["access_token"], "get_list"))
    # Same connection (stable id) after rotation.
    connections = (await http.get("/api/connections", headers=bearer(login["token"]))).json()
    assert [c["id"] for c in connections] == [connections[0]["id"]]

    # Reusing the rotated refresh token revokes the whole grant.
    r = await refresh(http, client, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert (await mcp_rpc(http, rotated["access_token"], "tools/list", {})).status_code == 401
    r = await refresh(http, client, rotated["refresh_token"])
    assert r.status_code == 400
    assert (await http.get("/api/connections", headers=bearer(login["token"]))).json() == []


async def test_emailed_link_only_continues_in_the_browser_that_started(app, http, mailer):
    """H1: the pending request never moves to another browser; the link is not burned by opening it elsewhere."""
    await admin_with_household(http, mailer)
    client = await register(http)
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge)).headers["location"]
    async with make_client(app) as laptop, make_client(app) as phone:
        page = await laptop.get(login_url)
        req = query(login_url)["req"]
        r = await laptop.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": ADMIN})
        assert r.status_code == 303
        mail = parse_email(mailer, ADMIN)
        assert mail.link_url == f"{BASE}/oauth/link/{mail.link_token}"
        link_path = f"/oauth/link/{mail.link_token}"

        page = await phone.get(link_path)
        assert page.status_code == 403
        assert (
            "This sign-in was started in a different browser. Go back to that window and type the code from this "
            "email: it&#39;s shown in the email." in page.text
        )
        assert mail.code not in page.text
        assert 'name="csrf"' not in page.text
        assert (await phone.post(link_path, data={"csrf": "nope"})).status_code == 403
        # Even a POST carrying the phone's own valid CSRF token doesn't move the request.
        phone_csrf = hash_token(f"csrf:{phone.cookies['oauth_browser']}:link:{mail.link_token}")
        r = await phone.post(link_path, data={"csrf": phone_csrf})
        assert r.status_code == 403 and "started in a different browser" in r.text

        # The laptop (which started it) can still use the same link.
        page = await laptop.get(link_path)
        assert page.status_code == 200 and "Continue connecting?" in page.text
        assert (await laptop.get(link_path)).status_code == 200  # GET doesn't consume the link
        assert (await laptop.post(link_path, data={"csrf": "nope"})).status_code == 403
        r = await laptop.post(link_path, data={"csrf": csrf_of(page.text)})
        assert r.status_code == 303
        back = await consent(laptop, r.headers["location"])
        # The link is single-use.
        assert (await laptop.get(link_path)).status_code == 404
    r = await exchange_code(http, client, query(back)["code"], p.verifier)
    assert r.status_code == 200, r.text


async def test_code_from_email_read_on_another_device_completes_in_starting_browser(app, http, mailer):
    """Cross-device completion stays possible by typing the code into the browser that started."""
    await admin_with_household(http, mailer)
    client = await register(http)
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge)).headers["location"]
    async with make_client(app) as laptop:
        consent_url = await login_with_code(laptop, mailer, login_url, ADMIN)
        back = await consent(laptop, consent_url)
    assert (await exchange_code(http, client, query(back)["code"], p.verifier)).status_code == 200


async def test_app_link_paths_do_not_serve_oauth_logins(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        page = await browser.get(login_url)
        await browser.post(
            "/oauth/login", data={"req": query(login_url)["req"], "csrf": csrf_of(page.text), "email": ADMIN}
        )
    mail = parse_email(mailer, ADMIN)
    # The OAuth email's link token and code can't be used as an app sign-in.
    assert (await http.get(f"/auth/link/{mail.link_token}")).status_code == 404
    r = await http.post("/api/auth/verify", json={"link_token": mail.link_token})
    assert r.status_code == 400
    r = await http.post("/api/auth/verify", json={"email": ADMIN, "code": mail.code})
    assert r.status_code == 400


async def test_deny_redirects_with_access_denied(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge, state="s1")).headers["location"]
    async with make_client(app) as browser:
        consent_url = await login_with_code(browser, mailer, login_url, ADMIN)
        back = await consent(browser, consent_url, decision="deny")
    params = query(back)
    assert params["error"] == "access_denied" and params["state"] == "s1" and params["iss"] == BASE
    assert "code" not in params


async def test_user_without_household_gets_error_page(app, http, mailer):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        consent_url = await login_with_code(browser, mailer, login_url, "nohome@example.com")
        page = await browser.get(consent_url)
        assert page.status_code == 403
        assert "household" in page.text and "join" in page.text.lower()


async def test_pending_request_is_bound_to_its_browser(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        consent_url = await login_with_code(browser, mailer, login_url, ADMIN)
    async with make_client(app) as other:
        assert (await other.get(login_url)).status_code == 403
        assert (await other.get(consent_url)).status_code == 403
        r = await other.post(
            "/oauth/consent", data={"req": query(consent_url)["req"], "csrf": "x", "decision": "allow"}
        )
        assert r.status_code == 403


async def test_login_post_requires_csrf(app, http, mailer):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        await browser.get(login_url)
        r = await browser.post("/oauth/login", data={"req": query(login_url)["req"], "csrf": "", "email": ADMIN})
        assert r.status_code == 403
    assert mailer.sent == []


async def test_wrong_code_shows_error_and_counts_attempts(app, http, mailer):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        page = await browser.get(login_url)
        req = query(login_url)["req"]
        r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": ADMIN})
        page = await browser.get(r.headers["location"])
        wrong = f"{(int(parse_email(mailer).code) + 1) % 1_000_000:06d}"
        r = await browser.post("/oauth/login/code", data={"req": req, "csrf": csrf_of(page.text), "code": wrong})
        assert r.status_code == 400 and "Invalid or expired code" in r.text
        assert "Check your email" in r.text


# ---------------------------------------------------------------------------- PKCE, redirects, resource


async def test_bad_pkce_verifier_is_rejected(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http)
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge)).headers["location"]
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, login_url, ADMIN))
    r = await exchange_code(http, client, query(back)["code"], pkce().verifier)
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_grant", "error_description": "incorrect code_verifier"}


async def test_plain_pkce_is_rejected(http):
    client = await register(http)
    r = await http.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": REDIRECT,
            "code_challenge": "abc",
            "code_challenge_method": "plain",
            "state": "s",
        },
    )
    assert r.status_code == 302
    assert query(r.headers["location"])["error"] == "invalid_request"


async def test_unregistered_redirect_uri_is_not_redirected_to(http):
    client = await register(http)
    r = await start_authorize(http, client, pkce().challenge, redirect_uri="https://evil.example.com/cb")
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"


async def test_registration_rejects_non_https_non_loopback_redirects(http):
    for uri in ("http://evil.example.com/cb", "myapp://callback"):
        r = await http.post("/register", json={"redirect_uris": [uri], "token_endpoint_auth_method": "none"})
        assert r.status_code == 400, uri
        assert r.json()["error"] == "invalid_redirect_uri"


async def test_loopback_redirect_matches_any_port(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http, ["http://127.0.0.1:33418/callback"])
    p = pkce()
    redirect = "http://127.0.0.1:51234/callback"
    r = await start_authorize(http, client, p.challenge, redirect_uri=redirect)
    assert r.status_code == 302 and "/oauth/login?req=" in r.headers["location"]
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, r.headers["location"], ADMIN))
    assert back.startswith(redirect + "?")
    r = await exchange_code(http, client, query(back)["code"], p.verifier, redirect_uri=redirect)
    assert r.status_code == 200, r.text
    # Path must still match, and loopback hosts are not interchangeable.
    r = await start_authorize(http, client, p.challenge, redirect_uri="http://127.0.0.1:5000/other")
    assert r.status_code == 400
    r = await start_authorize(http, client, p.challenge, redirect_uri="http://localhost:33418/callback")
    assert r.status_code == 400


async def test_foreign_resource_is_rejected(http):
    client = await register(http)
    r = await start_authorize(http, client, pkce().challenge, resource="https://other.example.com/mcp")
    assert r.status_code == 302
    params = query(r.headers["location"])
    assert r.headers["location"].startswith(REDIRECT) and params["error"] == "invalid_target"


async def test_missing_resource_is_accepted(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http)
    p = pkce()
    r = await start_authorize(http, client, p.challenge, resource=None)
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, r.headers["location"], ADMIN))
    tokens = (await exchange_code(http, client, query(back)["code"], p.verifier)).json()
    assert text_of(await call_tool(http, tokens["access_token"], "get_list")) == "The shopping list is empty."


async def test_confidential_client_with_secret(app, http, mailer):
    await admin_with_household(http, mailer)
    client = await register(http, auth_method="client_secret_post")
    assert client["client_secret"]
    async with app.state.session_factory() as s:
        row = await s.get(OAuthClient, client["client_id"])
        assert row is not None and row.client_name == "Claude"
    p = pkce()
    login_url = (await start_authorize(http, client, p.challenge)).headers["location"]
    async with make_client(app) as browser:
        back = await consent(browser, await login_with_code(browser, mailer, login_url, ADMIN))
    wrong = {**client, "client_secret": "wrong"}
    r = await exchange_code(http, wrong, query(back)["code"], p.verifier)
    assert r.status_code == 401
    r = await exchange_code(http, client, query(back)["code"], p.verifier)
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------- token lifetime, revocation, PATs


async def test_access_token_expires_after_an_hour_and_refresh_still_works(app, http, mailer, clock):
    await admin_with_household(http, mailer)
    tokens = await oauth_tokens(app, http, mailer, ADMIN)
    clock.advance(minutes=61)
    assert (await mcp_rpc(http, tokens["access_token"], "tools/list", {})).status_code == 401
    r = await refresh(http, tokens["client"], tokens["refresh_token"])
    assert r.status_code == 200, r.text
    assert (await mcp_rpc(http, r.json()["access_token"], "tools/list", {})).status_code == 200


async def test_revoke_endpoint_ends_the_grant_for_public_clients(app, http, mailer):
    await admin_with_household(http, mailer)
    tokens = await oauth_tokens(app, http, mailer, ADMIN)
    client = tokens["client"]
    r = await http.post("/revoke", data={"client_id": client["client_id"], "token": tokens["refresh_token"]})
    assert r.status_code == 200
    assert (await mcp_rpc(http, tokens["access_token"], "tools/list", {})).status_code == 401
    assert (await refresh(http, client, tokens["refresh_token"])).status_code == 400


async def test_revoking_connection_in_app_ends_mcp_access(app, http, mailer):
    admin = await admin_with_household(http, mailer)
    tokens = await oauth_tokens(app, http, mailer, ADMIN)
    connection = (await http.get("/api/connections", headers=bearer(admin["token"]))).json()[0]
    assert (
        await http.delete(f"/api/connections/{connection['id']}", headers=bearer(admin["token"]))
    ).status_code == 204
    assert (await mcp_rpc(http, tokens["access_token"], "tools/list", {})).status_code == 401
    assert (await refresh(http, tokens["client"], tokens["refresh_token"])).status_code == 400


async def test_oauth_access_token_is_not_valid_on_the_rest_api(app, http, mailer):
    await admin_with_household(http, mailer)
    tokens = await oauth_tokens(app, http, mailer, ADMIN)
    assert (await http.get("/api/list", headers=bearer(tokens["access_token"]))).status_code == 401


async def test_pat_works_on_mcp_and_app_token_does_not(http, mailer, app):
    admin = await admin_with_household(http, mailer)
    pat = await create_pat(http, admin["token"])
    result = await call_tool(http, pat, "add_items", {"items": [{"text": "Bread"}]})
    assert result["isError"] is False
    assert (await mcp_rpc(http, admin["token"], "tools/list", {})).status_code == 401
    async with app.state.session_factory() as s:
        kinds = set((await s.scalars(select(Session.kind))).all())
    assert kinds == {"app", "pat"}


async def test_plain_http_lan_base_url_disables_oauth_but_keeps_pats(tmp_path, mailer):
    settings = Settings(data_dir=tmp_path / "lan", public_base_url="http://192.168.1.5:8080", _env_file=None)
    app = create_app(settings, mailer=mailer)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://192.168.1.5:8080") as lan:
            assert (await lan.get("/.well-known/oauth-authorization-server")).status_code == 404
            assert (await lan.get("/healthz")).status_code == 200
            await lan.post("/api/auth/start", json={"email": "someone@example.com"})
            code = re.search(r"^(\d{6})$", mailer.sent[-1].text, re.M)
            assert code
            r = await lan.post("/api/auth/verify", json={"email": "someone@example.com", "code": code.group(1)})
            pat = await create_pat(lan, r.json()["token"])
            assert (await mcp_rpc(lan, pat, "tools/list", {})).status_code == 200
