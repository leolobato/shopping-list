"""Send again, visible limits and SMTP failures on the OAuth sign-in pages."""

from auth_helpers import ADMIN, admin_with_household, make_client, parse_email
from oauth_helpers import csrf_of, pkce, query, register, start_authorize

from shopping_server.mailer import MailerError


async def _code_page(app, http, mailer, browser):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    page = await browser.get(login_url)
    req = query(login_url)["req"]
    r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf_of(page.text), "email": ADMIN})
    assert r.status_code == 303
    page = await browser.get(r.headers["location"])
    assert "Check your email" in page.text
    return req, page


async def test_send_again_replaces_the_code(app, http, mailer, clock):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser:
        req, page = await _code_page(app, http, mailer, browser)
        assert 'action="/oauth/login/resend"' in page.text and "Send again" in page.text
        assert "only the newest email works" in page.text
        assert "Get a token instead" not in page.text  # the footer link is on the email step
        first = parse_email(mailer, ADMIN)
        csrf = csrf_of(page.text)

        # Within the cooldown: the page explains, nothing is sent.
        r = await browser.post("/oauth/login/resend", data={"req": req, "csrf": csrf})
        assert r.status_code == 429 and "before sending another email" in r.text
        assert "You can send again in" in r.text
        sent = len(mailer.sent)

        # CSRF is required.
        clock.advance(seconds=31)
        assert (await browser.post("/oauth/login/resend", data={"req": req, "csrf": "nope"})).status_code == 403
        assert len(mailer.sent) == sent

        r = await browser.post("/oauth/login/resend", data={"req": req, "csrf": csrf})
        assert r.status_code == 303 and r.headers["location"].endswith("&resent=1")
        page = await browser.get(r.headers["location"])
        assert "We sent a new email" in page.text
        second = parse_email(mailer, ADMIN)
        assert second.link_token != first.link_token

        # The older link no longer continues; the newest code does.
        assert (await browser.get(f"/oauth/link/{first.link_token}")).status_code == 404
        if first.code != second.code:
            r = await browser.post("/oauth/login/code", data={"req": req, "csrf": csrf, "code": first.code})
            assert r.status_code == 400
        r = await browser.post("/oauth/login/code", data={"req": req, "csrf": csrf, "code": second.code})
        assert r.status_code == 303 and "/oauth/consent" in r.headers["location"]


async def test_send_again_from_another_browser_is_refused(app, http, mailer, clock):
    await admin_with_household(http, mailer)
    async with make_client(app) as browser, make_client(app) as other:
        req, page = await _code_page(app, http, mailer, browser)
        await other.get("/oauth/login?req=" + req)  # gets its own cookie; the request isn't moved
        clock.advance(seconds=31)
        sent = len(mailer.sent)
        r = await other.post("/oauth/login/resend", data={"req": req, "csrf": csrf_of(page.text)})
        assert r.status_code == 403
        assert len(mailer.sent) == sent


async def test_login_page_shows_rate_limit_and_smtp_failure(app, http, mailer):
    client = await register(http)
    async with make_client(app) as browser:
        login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
        page = await browser.get(login_url)
        assert 'href="/connect"' in page.text and "Get a token instead" in page.text
        req = query(login_url)["req"]
        csrf = csrf_of(page.text)

        class Broken:
            async def send(self, message):  # noqa: ANN001
                raise MailerError("down")

        service = app.state.auth_service
        working = service._mailer
        service._mailer = Broken()
        r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf, "email": "x@example.com"})
        assert r.status_code == 503 and "Couldn&#39;t send the email" in r.text
        service._mailer = working

        for _ in range(8):
            r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf, "email": "x@example.com"})
            assert r.status_code == 303
        r = await browser.post("/oauth/login", data={"req": req, "csrf": csrf, "email": "x@example.com"})
        assert r.status_code == 429 and "Try again in 1 hour" in r.text


async def test_pending_request_lasts_an_hour(app, http, mailer, clock):
    client = await register(http)
    login_url = (await start_authorize(http, client, pkce().challenge)).headers["location"]
    async with make_client(app) as browser:
        r = await browser.get(login_url)
        assert "max-age=3600" in r.headers["set-cookie"].lower()
        clock.advance(minutes=59)
        assert (await browser.get(login_url)).status_code == 200
        clock.advance(minutes=2)
        assert (await browser.get(login_url)).status_code == 404
