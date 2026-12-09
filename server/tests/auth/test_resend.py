"""Send again, visible rate limits (429 + retry_after) and SMTP failures (503) on the app API."""

from pathlib import Path

from auth_helpers import ADMIN, BASE, FakeClock, bearer, make_client, parse_email, sign_in
from sqlalchemy import select

from shopping_server.config import Settings
from shopping_server.mailer import MailerError, MemoryMailer
from shopping_server.main import create_app
from shopping_server.models import LoginToken

EMAIL = "alice@example.com"


class FlakyMailer(MemoryMailer):
    """Fails while `broken` is set (like an SMTP outage), otherwise collects emails."""

    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    async def send(self, message):  # noqa: ANN001
        if self.broken:
            raise MailerError("connection refused")
        await super().send(message)


async def start(http, email=EMAIL, **extra):
    return await http.post("/api/auth/start", json={"email": email, **extra})


async def resend(http, login_id):
    return await http.post("/api/auth/resend", json={"login_id": login_id})


async def verify(http, code, email=EMAIL):
    return await http.post("/api/auth/verify", json={"email": email, "code": code})


def assert_429(r, *, at_most: int, contains: str = ""):
    assert r.status_code == 429, r.text
    body = r.json()
    assert set(body) == {"detail", "retry_after"}
    assert isinstance(body["retry_after"], int) and 0 < body["retry_after"] <= at_most
    assert r.headers["retry-after"] == str(body["retry_after"])
    assert contains in body["detail"]


# ---------------------------------------------------------------- resend


async def test_resend_sends_fresh_code_and_retires_the_previous_one(http, mailer, clock, app):
    login_id = (await start(http)).json()["login_id"]
    first = parse_email(mailer)
    clock.advance(seconds=30)
    r = await resend(http, login_id)
    assert r.status_code == 202 and r.json() == {"login_id": login_id}
    assert len(mailer.sent) == 2
    second = parse_email(mailer)
    assert second.link_token != first.link_token
    # Only the newest email works: the old row is expired, so neither its code nor its link is accepted.
    async with app.state.session_factory() as s:
        rows = (await s.scalars(select(LoginToken).order_by(LoginToken.created_at))).all()
    assert len(rows) == 2 and rows[0].expires_at == clock.now and rows[0].used_at is None
    assert rows[1].login_id_hash == rows[0].login_id_hash
    if first.code != second.code:
        assert (await verify(http, first.code)).status_code == 400
    assert (await http.get(f"/auth/link/{first.link_token}")).status_code == 404
    r = await verify(http, second.code)
    assert r.status_code == 200 and r.json()["user"]["email"] == EMAIL


async def test_resend_old_link_invalid_new_link_works(http, mailer, clock):
    login_id = (await start(http)).json()["login_id"]
    first = parse_email(mailer)
    clock.advance(seconds=31)
    assert (await resend(http, login_id)).status_code == 202
    second = parse_email(mailer)
    assert (await http.post("/api/auth/verify", json={"link_token": first.link_token})).status_code == 400
    assert (await http.post("/api/auth/verify", json={"link_token": second.link_token})).status_code == 200


async def test_resend_cooldown_is_30_seconds_per_mailbox(http, mailer, clock):
    login_id = (await start(http)).json()["login_id"]
    assert_429(await resend(http, login_id), at_most=30, contains="before sending another email")
    clock.advance(seconds=25)
    r = await resend(http, login_id)
    assert_429(r, at_most=5)
    assert r.json()["retry_after"] == 5 and "5 seconds" in r.json()["detail"]
    assert len(mailer.sent) == 1
    clock.advance(seconds=5)
    assert (await resend(http, login_id)).status_code == 202
    # A new start for the same mailbox (+tag ignored) also restarts the cooldown.
    clock.advance(seconds=30)
    await start(http, "Alice+x@example.com")
    assert_429(await resend(http, login_id), at_most=30)
    assert len(mailer.sent) == 3


async def test_resend_counts_against_the_per_email_limit(http, mailer, clock):
    login_id = (await start(http)).json()["login_id"]
    for _ in range(7):
        clock.advance(seconds=31)
        assert (await resend(http, login_id)).status_code == 202
    clock.advance(seconds=31)
    r = await resend(http, login_id)
    assert_429(r, at_most=3600, contains="Too many sign-in emails for this address")
    assert (await start(http)).status_code == 429
    assert len(mailer.sent) == 8
    # The newest email still works.
    assert (await verify(http, parse_email(mailer).code)).status_code == 200


async def test_resend_of_unknown_or_finished_sign_in_is_gone(http, mailer, clock):
    assert (await resend(http, "not-a-login-id")).status_code == 410
    login_id = (await start(http)).json()["login_id"]
    assert (await verify(http, parse_email(mailer).code)).status_code == 200
    clock.advance(seconds=31)
    r = await resend(http, login_id)
    assert r.status_code == 410 and "Enter your email again" in r.json()["detail"]
    assert len(mailer.sent) == 1


async def test_resend_keeps_invite_and_leaves_other_sign_ins_alone(http, mailer, clock, app):
    admin = await sign_in(http, mailer, ADMIN)
    household = (await http.post("/api/households", json={"name": "Home"}, headers=bearer(admin["token"]))).json()
    invite = (await http.post("/api/household/invites", headers=bearer(admin["token"]))).json()
    login_id = (await start(http, "bob@example.com", invite_code=invite["code"])).json()["login_id"]
    # A separate sign-in for the same email (say, another device) is not touched by this sign-in's resend.
    clock.advance(seconds=31)
    await start(http, "bob@example.com")
    other = parse_email(mailer, "bob@example.com")
    clock.advance(seconds=31)
    assert (await resend(http, login_id)).status_code == 202
    fresh = parse_email(mailer, "bob@example.com")
    async with app.state.session_factory() as s:
        rows = (await s.scalars(select(LoginToken).where(LoginToken.email == "bob@example.com"))).all()
    assert sorted(r.expires_at > clock.now for r in rows) == [False, True, True]
    assert (await http.post("/api/auth/verify", json={"link_token": other.link_token})).status_code == 200
    body = (await verify(http, fresh.code, "bob@example.com")).json()
    assert body["household"] == household


# ---------------------------------------------------------------- visible limits on start


async def test_start_429_carries_retry_after_for_ip_limit(app, clock):
    async with make_client(app, ip="1.2.3.4") as c:
        for i in range(20):
            assert (await start(c, f"user{i}@example.com")).status_code == 202
        clock.advance(minutes=10)
        r = await start(c, "another@example.com")
        assert_429(r, at_most=3600, contains="from this network")
        assert r.json()["retry_after"] == 50 * 60 and "50 minutes" in r.json()["detail"]


async def test_global_email_cap_shows_retry_after(tmp_path: Path):
    clock = FakeClock()
    settings = Settings(
        data_dir=tmp_path / "d", public_base_url=BASE, emails_per_hour=2, emails_per_day=100, _env_file=None
    )
    app = create_app(settings, mailer=MemoryMailer(), clock=clock)
    async with app.router.lifespan_context(app):
        for i in range(2):
            async with make_client(app, ip=f"10.0.0.{i}") as c:
                assert (await start(c, f"u{i}@example.com")).status_code == 202
        async with make_client(app, ip="10.0.0.9") as c:
            assert_429(await start(c, "u9@example.com"), at_most=3600, contains="paused")


# ---------------------------------------------------------------- SMTP failures


async def test_smtp_failure_on_start_is_503_and_costs_nothing(tmp_path: Path, caplog):
    clock = FakeClock()
    mailer = FlakyMailer()
    settings = Settings(data_dir=tmp_path / "d", public_base_url=BASE, _env_file=None)
    app = create_app(settings, mailer=mailer, clock=clock)
    async with app.router.lifespan_context(app), make_client(app) as http:
        mailer.broken = True
        for _ in range(10):  # more than the per-email limit: failed sends aren't counted
            r = await start(http)
            assert r.status_code == 503
            assert r.json() == {"detail": "Couldn't send the email. Try again in a moment."}
        assert "could not be sent" in caplog.text
        async with app.state.session_factory() as s:
            assert (await s.scalars(select(LoginToken))).all() == []
        mailer.broken = False
        r = await start(http)
        assert r.status_code == 202
        login_id = r.json()["login_id"]
        first = parse_email(mailer)

        # A failed resend keeps the previous email valid and doesn't start the cooldown.
        clock.advance(seconds=31)
        mailer.broken = True
        assert (await resend(http, login_id)).status_code == 503
        mailer.broken = False
        assert (await resend(http, login_id)).status_code == 202
        second = parse_email(mailer)
        assert second.link_token != first.link_token
        assert (await verify(http, second.code)).status_code == 200


async def test_email_says_one_hour_and_newest_email_wins(http, mailer):
    await start(http)
    message = mailer.sent[-1]
    for body in (message.text, message.html):
        assert "expire in 1 hour" in body
        assert "only the newest one works" in body
