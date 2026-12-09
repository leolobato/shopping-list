import aiosmtplib
import pytest

from shopping_server.config import Settings
from shopping_server.mailer import LogMailer, MailerError, OutgoingEmail, SmtpMailer, create_mailer

MESSAGE = OutgoingEmail(to="a@example.com", subject="Hi", text="plain 123456", html="<p>html 123456</p>")


@pytest.mark.parametrize(("port", "use_tls", "start_tls"), [(465, True, False), (587, False, True), (25, False, None)])
async def test_smtp_tls_mode_per_port(monkeypatch, port, use_tls, start_tls):
    calls = []

    async def fake_send(message, **kwargs):
        calls.append((message, kwargs))
        return {}, "ok"

    monkeypatch.setattr(aiosmtplib, "send", fake_send)
    settings = Settings(smtp_host="smtp.test", smtp_port=port, smtp_user="u", smtp_from="List <l@test>", _env_file=None)
    await SmtpMailer(settings).send(MESSAGE)
    message, kwargs = calls[0]
    assert kwargs["use_tls"] is use_tls and kwargs["start_tls"] is start_tls
    assert kwargs["hostname"] == "smtp.test" and kwargs["port"] == port and kwargs["username"] == "u"
    assert message["To"] == "a@example.com" and message["From"] == "List <l@test>"
    parts = {p.get_content_type(): p.get_content() for p in message.iter_parts()}
    assert "plain 123456" in parts["text/plain"] and "html 123456" in parts["text/html"]


async def test_smtp_failure_raises_mailer_error(monkeypatch):
    async def fail(message, **kwargs):
        raise aiosmtplib.SMTPConnectError("nope")

    monkeypatch.setattr(aiosmtplib, "send", fail)
    with pytest.raises(MailerError):
        await SmtpMailer(Settings(smtp_host="smtp.test", _env_file=None)).send(MESSAGE)


def test_create_mailer_selection():
    assert isinstance(create_mailer(Settings(dev_email_log=True, smtp_host="x", _env_file=None)), LogMailer)
    assert isinstance(create_mailer(Settings(_env_file=None)), LogMailer)
    assert isinstance(create_mailer(Settings(smtp_host="x", _env_file=None)), SmtpMailer)


async def test_log_mailer_logs_code_and_link(caplog):
    await LogMailer().send(MESSAGE)
    assert "123456" in caplog.text and "a@example.com" in caplog.text


async def test_start_returns_503_when_email_fails(app, http):
    class Broken:
        async def send(self, message):
            raise MailerError("down")

    app.state.auth_service._mailer = Broken()
    r = await http.post("/api/auth/start", json={"email": "a@example.com"})
    assert r.status_code == 503
