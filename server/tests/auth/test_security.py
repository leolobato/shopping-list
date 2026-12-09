"""M3 (email bombing), M4 (code brute force), M8 (PAT scope, app sessions), invites of removed members."""

from pathlib import Path

import pytest
from auth_helpers import ADMIN, BASE, FakeClock, admin_with_household, bearer, make_client, member_via_invite, sign_in
from sqlalchemy import select

from shopping_server.auth.emails import InvalidEmail, canonical_mailbox, validate_email
from shopping_server.auth.rate_limit import RateLimiter, ip_key
from shopping_server.config import Settings
from shopping_server.mailer import MemoryMailer
from shopping_server.main import create_app
from shopping_server.models import LoginFailure, Session

BAD_EMAILS = [
    "x <victim@corp.com>",
    "a@evil.com, victim@corp.com",
    "victim@corp.com,attacker@evil.com",
    '"Click http://evil" <victim@corp.com>',
    "victim@corp.com;attacker@evil.com",
    "a b@corp.com",
    "victim@corp",
    "victim@@corp.com",
    "victim@corp.com\nBcc: x@y.com",
    "(comment)victim@corp.com",
    ".victim@corp.com",
    "",
]


async def start(http, email="alice@example.com", **extra):
    return await http.post("/api/auth/start", json={"email": email, **extra})


# ---------------------------------------------------------------- M3: single plain address, canonical limits, cap


@pytest.mark.parametrize("raw", BAD_EMAILS)
def test_validate_email_rejects_anything_but_one_plain_address(raw):
    with pytest.raises(InvalidEmail):
        validate_email(raw)


def test_validate_email_accepts_and_normalises():
    assert validate_email("  Ann.Lee+list@Example.co.uk ") == "ann.lee+list@example.co.uk"
    assert canonical_mailbox("Ann+x@Example.com") == "ann@example.com"
    assert canonical_mailbox("+x@example.com") == "+x@example.com"


@pytest.mark.parametrize("raw", BAD_EMAILS)
async def test_rest_rejects_bad_addresses(http, mailer, raw):
    assert (await start(http, raw)).status_code == 422
    assert mailer.sent == []


async def test_per_email_limit_ignores_plus_tags(http, mailer):
    for i in range(8):
        assert (await start(http, f"victim+{i}@gmail.com")).status_code == 202
    assert (await start(http, "victim+8@gmail.com")).status_code == 429
    assert (await start(http, "VICTIM@gmail.com")).status_code == 429
    assert (await start(http, "other@gmail.com")).status_code == 202
    # The stored identity keeps the tag.
    assert {m.to for m in mailer.sent} >= {"victim+0@gmail.com", "victim+4@gmail.com"}


async def test_global_email_caps(tmp_path: Path):
    clock = FakeClock()
    settings = Settings(
        data_dir=tmp_path / "d", public_base_url=BASE, emails_per_hour=3, emails_per_day=4, _env_file=None
    )
    mailer = MemoryMailer()
    app = create_app(settings, mailer=mailer, clock=clock)
    async with app.router.lifespan_context(app):
        for i in range(3):
            async with make_client(app, ip=f"10.0.0.{i}") as c:
                assert (await start(c, f"u{i}@example.com")).status_code == 202
        async with make_client(app, ip="10.0.0.9") as c:
            r = await start(c, "u9@example.com")
            assert r.status_code == 429 and "paused" in r.json()["detail"]
            clock.advance(hours=1, seconds=1)
            assert (await start(c, "u9@example.com")).status_code == 202
            assert (await start(c, "u10@example.com")).status_code == 429  # 4 per day
            clock.advance(days=1)
            assert (await start(c, "u10@example.com")).status_code == 202
    assert len(mailer.sent) == 5


async def test_ip_limit_keys_ipv6_by_64(app):
    async with make_client(app, ip="2001:db8:1:2::1") as a, make_client(app, ip="2001:db8:1:2:ffff::9") as b:
        for i in range(20):
            assert (await start(a if i % 2 else b, f"user{i}@example.com")).status_code == 202
        assert (await start(a, "another@example.com")).status_code == 429
    async with make_client(app, ip="2001:db8:1:3::1") as c:
        assert (await start(c, "another@example.com")).status_code == 202


def test_ip_key_and_limiter_purge():
    assert ip_key("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64"
    assert ip_key("::ffff:10.0.0.1") == "10.0.0.1"
    assert ip_key("1.2.3.4") == "1.2.3.4" and ip_key(None) is None
    clock = FakeClock()
    limiter = RateLimiter(2, __import__("datetime").timedelta(hours=1), clock)
    limiter.hit("a")
    limiter.hit("b")
    clock.advance(hours=2)
    limiter.hit("c")
    assert limiter.purge() == 2 and len(limiter) == 1


# ---------------------------------------------------------------- M4: persisted failed-code cap


async def test_failed_codes_are_capped_per_email_across_logins(http, mailer, app, clock):
    for _ in range(3):
        await start(http)
    for i in range(10):
        r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": f"{i:06d}"})
        assert r.status_code == 400
        if i % 4 == 3:  # fresh login rows don't reset the budget
            await start(http)
    async with app.state.session_factory() as s:
        assert len((await s.scalars(select(LoginFailure))).all()) == 10
    await start(http)
    code = [m for m in mailer.sent if m.to == "alice@example.com"][-1].text
    right = next(line for line in code.splitlines() if line.isdigit() and len(line) == 6)
    r = await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": right})
    assert r.status_code == 429 and "Too many wrong codes" in r.json()["detail"]
    # The emailed link still works (the cap is on guessing codes only).
    link = next(line for line in code.splitlines() if "/auth/link/" in line).rsplit("/", 1)[1]
    assert (await http.post("/api/auth/verify", json={"link_token": link})).status_code == 200
    # After 24 h the budget is back.
    clock.advance(hours=24, seconds=1)
    await start(http)
    message = [m for m in mailer.sent if m.to == "alice@example.com"][-1].text
    right = next(line for line in message.splitlines() if line.isdigit() and len(line) == 6)
    assert (await http.post("/api/auth/verify", json={"email": "alice@example.com", "code": right})).status_code == 200


async def test_failures_without_a_live_login_are_not_recorded(http, app):
    for i in range(12):
        await http.post("/api/auth/verify", json={"email": "ghost@example.com", "code": f"{i:06d}"})
    async with app.state.session_factory() as s:
        assert (await s.scalars(select(LoginFailure))).all() == []


# ---------------------------------------------------------------- M8: PAT scope


async def test_pat_is_limited_to_list_routes(http, mailer):
    admin = await admin_with_household(http, mailer)
    pat = (await http.post("/api/tokens", json={"name": "cli"}, headers=bearer(admin["token"]))).json()["token"]
    h = bearer(pat)
    allowed = [
        ("GET", "/api/list", None),
        ("POST", "/api/ops", {"ops": []}),
        ("POST", "/api/recipes/parse", {"text": "Milk\nEggs"}),
        ("GET", "/api/me", None),
    ]
    for method, path, body in allowed:
        r = await http.request(method, path, json=body, headers=h)
        assert r.status_code == 200, (path, r.text)
    refused = [
        ("GET", "/api/tokens", None),
        ("POST", "/api/tokens", {"name": "persist"}),
        ("GET", "/api/connections", None),
        ("POST", "/api/household/invites", None),
        ("GET", "/api/household/invites", None),
        ("GET", "/api/household", None),
        ("PATCH", "/api/household", {"llm_cleanup": True}),
        ("POST", "/api/household/leave", None),
        ("DELETE", "/api/household/members/x", None),
        ("PATCH", "/api/me", {"name": "x"}),
        ("POST", "/api/households/join", {"invite_code": "ABCDEFGH"}),
        ("GET", "/api/sessions", None),
        ("POST", "/api/sessions/revoke-others", None),
    ]
    for method, path, body in refused:
        r = await http.request(method, path, json=body, headers=h)
        assert r.status_code == 403, (path, r.status_code)
        assert "Personal access tokens" in r.json()["detail"]


# ---------------------------------------------------------------- M8: app sessions


async def test_list_and_revoke_other_sessions(http, mailer):
    phone = await admin_with_household(http, mailer)
    mac = await sign_in(http, mailer, ADMIN)
    ipad = await sign_in(http, mailer, ADMIN)
    other_user = await sign_in(http, mailer, "eve@example.com")

    sessions = (await http.get("/api/sessions", headers=bearer(mac["token"]))).json()
    assert len(sessions) == 3 and [s["current"] for s in sessions] == [False, True, False]
    assert set(sessions[0]) == {"id", "name", "created_at", "last_used_at", "current"}

    # Revoke one by id; someone else's id is 404.
    ipad_id = sessions[2]["id"]
    assert (await http.delete(f"/api/sessions/{ipad_id}", headers=bearer(other_user["token"]))).status_code == 404
    assert (await http.delete(f"/api/sessions/{ipad_id}", headers=bearer(mac["token"]))).status_code == 204
    assert (await http.get("/api/me", headers=bearer(ipad["token"]))).status_code == 401

    # Sign out everywhere else: the caller stays, the other device and other users are untouched.
    r = await http.post("/api/sessions/revoke-others", headers=bearer(mac["token"]))
    assert r.status_code == 200 and r.json() == {"revoked": 1}
    assert (await http.get("/api/me", headers=bearer(phone["token"]))).status_code == 401
    assert (await http.get("/api/me", headers=bearer(mac["token"]))).status_code == 200
    assert (await http.get("/api/me", headers=bearer(other_user["token"]))).status_code == 200
    assert (await http.post("/api/sessions/revoke-others", headers=bearer(mac["token"]))).json() == {"revoked": 0}


async def test_revoke_others_keeps_pats(http, mailer):
    admin = await admin_with_household(http, mailer)
    pat = (await http.post("/api/tokens", json={"name": "cli"}, headers=bearer(admin["token"]))).json()["token"]
    await http.post("/api/sessions/revoke-others", headers=bearer(admin["token"]))
    assert (await http.get("/api/list", headers=bearer(pat))).status_code == 200


async def test_app_sessions_expire_after_90_idle_days(http, mailer, app, clock):
    login = await sign_in(http, mailer, "alice@example.com")
    clock.advance(days=89)
    assert (await http.get("/api/me", headers=bearer(login["token"]))).status_code == 200  # slides
    clock.advance(days=89)
    assert (await http.get("/api/me", headers=bearer(login["token"]))).status_code == 200
    clock.advance(days=90, seconds=1)
    assert (await http.get("/api/me", headers=bearer(login["token"]))).status_code == 401
    other = await sign_in(http, mailer, "alice@example.com")
    assert (await http.get("/api/sessions", headers=bearer(other["token"]))).json()[0]["current"] is True
    assert len((await http.get("/api/sessions", headers=bearer(other["token"]))).json()) == 1


# ---------------------------------------------------------------- invites of removed / leaving members


async def test_removed_members_invites_are_revoked(http, mailer):
    admin = await admin_with_household(http, mailer)
    member = await member_via_invite(http, mailer, admin["token"], "member@example.com")
    invite = (await http.post("/api/household/invites", headers=bearer(member["token"]))).json()
    own = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()
    r = await http.delete(f"/api/household/members/{member['user']['id']}", headers=bearer(admin["token"]))
    assert r.status_code == 204
    codes = {i["code"] for i in (await http.get("/api/household/invites", headers=bearer(admin["token"]))).json()}
    assert invite["code"] not in codes and own["code"] in codes
    assert (await http.get(f"/invite/{invite['code']}")).status_code == 404


async def test_leaving_members_invites_are_revoked(http, mailer):
    admin = await admin_with_household(http, mailer)
    member = await member_via_invite(http, mailer, admin["token"], "member@example.com")
    invite = (await http.post("/api/household/invites", headers=bearer(member["token"]))).json()
    assert (await http.post("/api/household/leave", headers=bearer(member["token"]))).status_code == 204
    assert (await http.get(f"/invite/{invite['code']}")).status_code == 404


async def test_sessions_table_untouched_by_poll(http, app):
    assert (await http.post("/api/auth/poll", json={"login_id": "x"})).status_code == 410
    async with app.state.session_factory() as s:
        assert (await s.scalars(select(Session))).all() == []
