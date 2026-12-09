"""Email address validation shared by the REST API and the OAuth sign-in form.

Only a single plain address (`local@domain.tld`) is accepted: no display names (`Name <a@b.c>`), comments, quoted local
parts, lists (`a@b.c, d@e.f`) or whitespace, so a sign-in email can never be sent to more than the one mailbox typed.
"""

import re

MAX_EMAIL_LENGTH = 254

_LOCAL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_TLD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]$|^[A-Za-z]{2,}$")

INVALID_EMAIL = "Enter a single valid email address."


class InvalidEmail(ValueError):
    pass


def validate_email(raw: str) -> str:
    """Returns the address trimmed and lower-cased, or raises `InvalidEmail`."""
    email = raw.strip().lower() if isinstance(raw, str) else ""
    if not email or len(email) > MAX_EMAIL_LENGTH or email.count("@") != 1:
        raise InvalidEmail(INVALID_EMAIL)
    local, domain = email.split("@")
    if not local or len(local) > 64 or not _LOCAL_RE.match(local):
        raise InvalidEmail(INVALID_EMAIL)
    labels = domain.split(".")
    if len(labels) < 2 or not all(_LABEL_RE.match(label) for label in labels) or not _TLD_RE.match(labels[-1]):
        raise InvalidEmail(INVALID_EMAIL)
    return email


def canonical_mailbox(email: str) -> str:
    """Key for per-mailbox limits: lower-case, `+tag` removed (`Ann+x@Example.com` -> `ann@example.com`).

    Only for limiter keys: the stored identity stays the address as typed (lower-cased).
    """
    local, _, domain = email.strip().lower().rpartition("@")
    return f"{local.split('+', 1)[0] or local}@{domain}"
