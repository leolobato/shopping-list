from datetime import UTC, datetime


def utcnow() -> datetime:
    """Current time as an aware UTC datetime. Single seam for time so tests can inject a clock."""
    return datetime.now(UTC)
