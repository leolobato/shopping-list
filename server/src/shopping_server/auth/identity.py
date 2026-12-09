from dataclasses import dataclass


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    household_id: str | None
    # Session the request authenticated with (None when injected by tests/overrides).
    session_id: str | None = None
    # "app" or "pat" (None when injected by tests/overrides).
    kind: str | None = None


@dataclass(frozen=True)
class HouseholdUser:
    user_id: str
    household_id: str
