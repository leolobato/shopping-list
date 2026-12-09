from datetime import datetime
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from shopping_server.auth.emails import validate_email

# A single plain address (same validator as the OAuth sign-in form): no display names, lists or whitespace.
Email = Annotated[str, StringConstraints(max_length=320), AfterValidator(validate_email)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
UserName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Secret = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
InviteCode = Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)]
Staple = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------- auth


class StartRequest(BaseModel):
    email: Email
    invite_code: InviteCode | None = None


class StartResponse(BaseModel):
    login_id: str


class ResendRequest(BaseModel):
    login_id: Secret


class VerifyRequest(BaseModel):
    email: Email | None = None
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12)] | None = None
    link_token: Secret | None = None

    @model_validator(mode="after")
    def _one_method(self) -> Self:
        if self.link_token is None and (self.email is None or self.code is None):
            raise ValueError("Provide either {email, code} or {link_token}")
        return self


class UserOut(ORMModel):
    id: str
    email: str
    name: str


class HouseholdSummary(ORMModel):
    id: str
    name: str


class LoginResponse(BaseModel):
    token: str
    user: UserOut
    household: HouseholdSummary | None


class MeOut(UserOut):
    household: HouseholdSummary | None
    can_create_household: bool


class MePatch(BaseModel):
    name: UserName


# ---------------------------------------------------------------- household


class HouseholdCreate(BaseModel):
    name: Name


class JoinRequest(BaseModel):
    invite_code: InviteCode


class HouseholdSettings(BaseModel):
    staples: list[str]
    llm_cleanup: bool


class HouseholdOut(BaseModel):
    id: str
    name: str
    members: list[UserOut]
    settings: HouseholdSettings
    llm_available: bool


class HouseholdPatch(BaseModel):
    name: Name | None = None
    staples: Annotated[list[Staple], Field(max_length=500)] | None = None
    llm_cleanup: bool | None = None


class InviteOut(BaseModel):
    code: str
    url: str
    expires_at: datetime


# ---------------------------------------------------------------- tokens / connections


class TokenCreate(BaseModel):
    name: Name


class TokenOut(ORMModel):
    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None


class TokenCreated(TokenOut):
    token: str


class ConnectionOut(BaseModel):
    id: str
    client_id: str | None
    client_name: str
    created_at: datetime
    last_used_at: datetime | None


# ---------------------------------------------------------------- app sessions (devices)


class SessionOut(BaseModel):
    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None
    # True for the session the request authenticated with.
    current: bool


class RevokeOthersOut(BaseModel):
    revoked: int
