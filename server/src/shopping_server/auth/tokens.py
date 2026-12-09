"""Secret generation and hashing. Only SHA-256 hashes of secrets are stored."""

import hashlib
import hmac
import secrets

# No 0/O or 1/I so codes survive being read aloud or typed from a screenshot.
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
INVITE_CODE_LENGTH = 8
PAT_PREFIX = "pat_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_code(login_token_id: str, code: str) -> str:
    """Login codes are salted with their row id so equal codes never share a hash."""
    return hash_token(f"{login_token_id}:{code}")


def hashes_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def new_login_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def new_pat() -> str:
    return PAT_PREFIX + secrets.token_urlsafe(32)


def new_invite_code() -> str:
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def normalize_invite_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def normalize_email(email: str) -> str:
    return email.strip().lower()
