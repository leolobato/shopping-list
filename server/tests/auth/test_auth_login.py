import asyncio

from auth_helpers import ADMIN, BASE, bearer, make_client, parse_email, sign_in
from sqlalchemy import select

from shopping_server.auth.tokens import hash_token
from shopping_server.models import LoginToken, Session, User


async def start(http, email="alice@example.com", **extra):
    return await http.post("/api/auth/start", json={"email": email, **extra})


# ---------------------------------------------------------------- start


async def test_start_sends_email_with_app_link_and_code(http, mailer):
    r = await start(http, "  Alice@Example.com ")
    assert r.status_code == 202
    assert set(r.json()) == {"login_id"}
    message = mailer.sent[-1]
    assert message.to == "alice@example.com"
    mail = parse_email(mailer)
    assert mail.link_url == f"{BASE}/auth/link/{mail.link_token}"
    assert mail.code in message.subject
    assert mail.link_url in message.html and mail.code in message.html


async def test_start_stores_only_hashes(http, mailer, app):
    login_id = (await start(http)).json()["login_id"]
    mail = parse_email(mailer)
    async with app.state.session_factory() as s:
        row = await s.scalar(select(LoginToken))
    stored = {row.code_hash, row.link_token_hash}
    assert not stored & {mail.code, mail.link_token, login_id}
    assert row.login_id_hash == hash_token(login_id)  # `auth/resend` finds the sign-in by it


async def test_start_is_enumeration_safe(http, mailer):
    await sign_in(http, mailer, "known@example.com")
    known = await start(http, "known@example.com")
    unknown = await start(http, "nobody@example.com")
    assert known.status_code == unknown.status_code == 202
    assert set(known.json()) == set(unknown.json()) == {"login_id"}
    assert {m.to for m in mailer.sent[-2:]} == {"known@example.com", "nobody@example.com"}


async def test_start_rejects_invalid_email(http):
    assert (await start(http, "not-an-email")).status_code == 422


async def test_start_rate_limited_per_email(app, http, mailer, clock):
    for _ in range(8):
        assert (await start(http, "a@example.com")).status_code == 202
    assert (await start(http, "A@example.com")).status_code == 429
    assert len(mailer.sent) == 8
    # Same response whether or not the account exists.
    async with make_client(app, ip="10.0.0.2") as c:
        await sign_in(c, mailer, "known@example.com")
        for _ in range(7):
            await start(c, "known@example.com")
    async with make_client(app, ip="10.0.0.3") as c:
        for _ in range(8):
            await start(c, "ghost@example.com")
    async with make_client(app, ip="10.0.0.4") as c:
        known, ghost = await start(c, "known@example.com"), await start(c, "ghost@example.com")
    assert known.status_code == ghost.status_code == 429
    assert known.json() == ghost.json()
    assert known.headers["retry-after"] == ghost.headers["retry-after"] == str(known.json()["retry_after"])
    # Other emails are unaffected; the window slides after an hour.
    assert (await start(http, "b@example.com")).status_code == 202
    clock.advance(hours=1, seconds=1)
    assert (await start(http, "a@example.com")).status_code == 202


async def test_start_rate_limited_per_ip(app, clock):
    async with make_client(app, ip="1.2.3.4") as c1, make_client(app, ip="5.6.7.8") as c2:
        for i in range(20):
            assert (await start(c1, f"user{i}@example.com")).status_code == 202
        assert (await start(c1, "another@example.com")).status_code == 429
        assert (await start(c2, "another@example.com")).status_code == 202
        clock.advance(hours=1, seconds=1)
        assert (await start(c1, "another@example.com")).status_code == 202


# ---------------------------------------------------------------- verify by code


async def test_code_flow_creates_user_and_session(http, mailer, app):
    await start(http, "Alice@Example.com")
    code = parse_email(mailer).code
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": code})
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["email"] == "alice@example.com"
    assert body["user"]["name"] == "alice"
    assert body["household"] is None
    me = await http.get("/api/me", headers=bearer(body["token"]))
    assert me.status_code == 200
    assert me.json()["id"] == body["user"]["id"]
    async with app.state.session_factory() as s:
        session = await s.scalar(select(Session))
    assert session.kind == "app" and session.token_hash != body["token"]
    # Single use.
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": code})
    assert r.status_code == 400


async def test_code_flow_reuses_existing_user(http, mailer, app):
    first = await sign_in(http, mailer, "alice@example.com")
    second = await sign_in(http, mailer, "ALICE@example.com")
    assert first["user"]["id"] == second["user"]["id"]
    assert first["token"] != second["token"]
    async with app.state.session_factory() as s:
        assert len((await s.scalars(select(User))).all()) == 1


async def test_wrong_code_unknown_email_and_expired_look_the_same(http, mailer, clock):
    await start(http)
    code = parse_email(mailer).code
    wrong = "000000" if code != "000000" else "111111"
    r_wrong = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": wrong})
    r_unknown = await http.post("/api/auth/verify", json={"email": "nobody@example.com", "code": code})
    clock.advance(minutes=60, seconds=1)
    r_expired = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": code})
    assert r_wrong.status_code == r_unknown.status_code == r_expired.status_code == 400
    assert r_wrong.json() == r_unknown.json() == r_expired.json()


async def test_code_valid_until_expiry(http, mailer, clock):
    await start(http)
    code = parse_email(mailer).code
    clock.advance(minutes=59, seconds=59)
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": code})
    assert r.status_code == 200


async def test_attempt_limit(http, mailer):
    await start(http)
    code = parse_email(mailer).code
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": wrong})
        assert r.status_code == 400
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": code})
    assert r.status_code == 400


async def test_resend_keeps_older_code_valid_but_shares_attempts(http, mailer):
    await start(http)
    first = parse_email(mailer).code
    await start(http)
    second = parse_email(mailer).code
    wrong = next(c for c in ("000000", "111111", "222222") if c not in {first, second})
    for _ in range(4):
        await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": wrong})
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": first})
    assert r.status_code == 200
    # One wrong try left on the remaining token; after it, even the right code fails.
    await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": wrong})
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": second})
    assert r.status_code == 400


async def test_verify_requires_code_or_link(http):
    assert (await http.post("/api/auth/verify", json={"email": "a@example.com"})).status_code == 422
    assert (await http.post("/api/auth/verify", json={})).status_code == 422


# ---------------------------------------------------------------- verify by app link


async def test_app_link_flow(http, mailer):
    await start(http)
    mail = parse_email(mailer)
    r = await http.post("/api/auth/verify", json={"link_token": mail.link_token})
    assert r.status_code == 200
    assert r.json()["user"]["email"] == "alice@example.com"
    # Consumed: neither the link nor the code works again.
    assert (await http.post("/api/auth/verify", json={"link_token": mail.link_token})).status_code == 400
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": mail.code})
    assert r.status_code == 400


async def test_app_link_expired_and_unknown(http, mailer, clock):
    await start(http)
    mail = parse_email(mailer)
    assert (await http.post("/api/auth/verify", json={"link_token": "nope"})).status_code == 400
    clock.advance(minutes=61)
    assert (await http.post("/api/auth/verify", json={"link_token": mail.link_token})).status_code == 400


# ---------------------------------------------------------------- the link in a browser (no approve, no poll)


async def test_link_in_browser_never_signs_in(http, mailer, app):
    login_id = (await start(http)).json()["login_id"]
    mail = parse_email(mailer)

    page = await http.get(f"/auth/link/{mail.link_token}")
    assert page.status_code == 200
    assert "Open this email on the iPhone or Mac where you're signing in" in page.text
    assert "type the code from the email into the app" in page.text
    assert "<form" not in page.text and mail.code not in page.text
    assert "approve" not in page.text.lower()
    assert page.headers["cache-control"] == "no-store"
    # Nothing to POST to any more.
    assert (await http.post(f"/auth/link/{mail.link_token}")).status_code == 405
    async with app.state.session_factory() as s:
        row = await s.scalar(select(LoginToken))
        assert row.approved_at is None and row.used_at is None
        assert await s.scalar(select(Session)) is None

    # Old app builds polling get a clear "gone", never a session.
    r = await http.post("/api/auth/poll", json={"login_id": login_id})
    assert r.status_code == 410
    assert r.json()["status"] == "expired" and "token" not in r.json()

    # The app holding the link (Universal Link) still signs in.
    r = await http.post("/api/auth/verify", json={"link_token": mail.link_token})
    assert r.status_code == 200


async def test_attacker_cannot_collect_a_session_by_polling(app, mailer):
    """H1: an attacker starts a sign-in for the victim's email; the victim opens the link in a browser."""
    async with make_client(app, ip="203.0.113.9") as attacker, make_client(app, ip="198.51.100.7") as victim:
        login_id = (await start(attacker, ADMIN)).json()["login_id"]
        mail = parse_email(mailer, ADMIN)
        await victim.get(f"/auth/link/{mail.link_token}")
        await victim.post(f"/auth/link/{mail.link_token}")
        r = await attacker.post("/api/auth/poll", json={"login_id": login_id})
        assert r.status_code == 410 and "token" not in r.json()
    async with app.state.session_factory() as s:
        assert await s.scalar(select(Session)) is None


async def test_link_page_after_use_or_expiry(http, mailer, clock):
    await start(http)
    mail = parse_email(mailer)
    await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": mail.code})
    r = await http.get(f"/auth/link/{mail.link_token}")
    assert r.status_code == 404 and "expired" in r.text.lower()

    await start(http, "bob@example.com")
    mail = parse_email(mailer, "bob@example.com")
    clock.advance(minutes=61)
    assert (await http.get(f"/auth/link/{mail.link_token}")).status_code == 404


async def test_poll_without_body_is_gone(http):
    r = await http.post("/api/auth/poll")
    assert r.status_code == 410
    assert r.json()["status"] == "expired"


async def test_email_names_the_request_time_and_never_says_approve(http, mailer, clock):
    await start(http)
    message = mailer.sent[-1]
    for body in (message.text, message.html):
        assert "1 Jan 2026, 12:00 UTC" in body
        assert "didn't request this, ignore this email" in body
        assert "approve" not in body.lower()


# ---------------------------------------------------------------- oauth variant, invites on start


async def test_oauth_login_uses_oauth_link_path_and_is_not_usable_by_app(app, mailer, http):
    service = app.state.auth_service
    await service.start("alice@example.com", ip=None, oauth_request_id="req-1")
    mail = parse_email(mailer)
    assert mail.link_url == f"{BASE}/oauth/link/{mail.link_token}"
    assert (await http.post("/api/auth/verify", json={"link_token": mail.link_token})).status_code == 400
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": mail.code})
    assert r.status_code == 400
    assert (await http.get(f"/auth/link/{mail.link_token}")).status_code == 404


async def test_invite_code_on_start_is_applied_on_verify(http, mailer):
    admin = await sign_in(http, mailer, ADMIN)
    household = (await http.post("/api/households", json={"name": "Home"}, headers=bearer(admin["token"]))).json()
    invite = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()
    body = await sign_in(http, mailer, "bob@example.com", invite_code=invite["code"].lower())
    assert body["household"] == household


async def test_invalid_invite_on_start_still_logs_in(http, mailer):
    body = await sign_in(http, mailer, "bob@example.com", invite_code="ZZZZZZZZ")
    assert body["household"] is None


# ---------------------------------------------------------------- bearer sessions


async def test_missing_or_bad_token_is_401(http):
    r = await http.get("/api/me")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert (await http.get("/api/me", headers=bearer("garbage"))).status_code == 401
    assert (await http.get("/api/me", headers={"Authorization": "Basic abc"})).status_code == 401


async def test_logout_revokes_session(http, mailer):
    token = (await sign_in(http, mailer, "alice@example.com"))["token"]
    other = (await sign_in(http, mailer, "alice@example.com"))["token"]
    assert (await http.post("/api/auth/logout", headers=bearer(token))).status_code == 204
    assert (await http.get("/api/me", headers=bearer(token))).status_code == 401
    assert (await http.get("/api/me", headers=bearer(other))).status_code == 200


async def test_last_used_at_updated_at_most_once_per_minute(http, mailer, app, clock):
    token = (await sign_in(http, mailer, "alice@example.com"))["token"]

    async def last_used():
        async with app.state.session_factory() as s:
            return (await s.scalar(select(Session))).last_used_at

    await http.get("/api/me", headers=bearer(token))
    first = await last_used()
    assert first == clock.now
    clock.advance(seconds=30)
    await http.get("/api/me", headers=bearer(token))
    assert await last_used() == first
    clock.advance(seconds=31)
    await http.get("/api/me", headers=bearer(token))
    assert await last_used() == clock.now


async def test_user_without_household_gets_403_on_list(http, mailer):
    token = (await sign_in(http, mailer, "alice@example.com"))["token"]
    assert (await http.get("/api/list", headers=bearer(token))).status_code == 403


async def test_me_patch_and_can_create_household(http, mailer):
    admin = await sign_in(http, mailer, ADMIN)
    user = await sign_in(http, mailer, "alice@example.com")
    assert (await http.get("/api/me", headers=bearer(admin["token"]))).json()["can_create_household"] is True
    me = (await http.get("/api/me", headers=bearer(user["token"]))).json()
    assert me["can_create_household"] is False and me["household"] is None
    r = await http.patch("/api/me", json={"name": "  Alice  "}, headers=bearer(user["token"]))
    assert r.status_code == 200 and r.json()["name"] == "Alice"


async def test_concurrent_wrong_codes_respect_attempt_limit(http, mailer, app):
    await start(http)
    code = parse_email(mailer).code
    wrong = "000000" if code != "000000" else "111111"
    results = await asyncio.gather(
        *[http.post("/api/auth/verify", json={"email": "alice@example.com", "code": wrong}) for _ in range(20)]
    )
    assert {r.status_code for r in results} == {400}
    async with app.state.session_factory() as s:
        assert (await s.scalar(select(LoginToken))).attempts == 5
