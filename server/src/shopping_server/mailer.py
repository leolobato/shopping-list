"""Outgoing email. Named `mailer` to avoid shadowing the stdlib `email` package."""

import logging
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

import aiosmtplib

from shopping_server.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str


class MailerError(Exception):
    """The email could not be handed to the SMTP server."""


class Mailer(Protocol):
    async def send(self, message: OutgoingEmail) -> None: ...


class LogMailer:
    """`DEV_EMAIL_LOG=true`: log the email (including code and link) instead of sending it."""

    async def send(self, message: OutgoingEmail) -> None:
        logger.warning("DEV_EMAIL_LOG email to %s: %s\n%s", message.to, message.subject, message.text)


class MemoryMailer:
    """Collects emails in memory (tests)."""

    def __init__(self) -> None:
        self.sent: list[OutgoingEmail] = []

    async def send(self, message: OutgoingEmail) -> None:
        self.sent.append(message)


def smtp_tls_mode(port: int) -> tuple[bool, bool | None]:
    """(use_tls, start_tls): 465 implicit TLS; 587 requires STARTTLS; other ports use STARTTLS when offered."""
    if port == 465:
        return True, False
    if port == 587:
        return False, True
    return False, None


class SmtpMailer:
    """Sends through aiosmtplib with the TLS mode given by `smtp_tls_mode`."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def send(self, message: OutgoingEmail) -> None:
        s = self._settings
        sender = s.smtp_from or s.smtp_user or "shopping-list@localhost"
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = message.to
        msg["Subject"] = message.subject
        msg.set_content(message.text)
        msg.add_alternative(message.html, subtype="html")
        use_tls, start_tls = smtp_tls_mode(s.smtp_port)
        try:
            await aiosmtplib.send(
                msg,
                hostname=s.smtp_host,
                port=s.smtp_port,
                username=s.smtp_user or None,
                password=s.smtp_password or None,
                use_tls=use_tls,
                start_tls=start_tls,
                timeout=15,
            )
        except (aiosmtplib.SMTPException, OSError) as exc:
            logger.exception("Sending email to %s failed", message.to)
            raise MailerError(str(exc)) from exc


def create_mailer(settings: Settings) -> Mailer:
    if settings.dev_email_log:
        return LogMailer()
    if not settings.smtp_host:
        logger.warning("SMTP_HOST is not set: sign-in emails will only be logged")
        return LogMailer()
    return SmtpMailer(settings)
