from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shopping_server.clock import utcnow


class UtcDateTime(TypeDecorator):
    """Stores datetimes as naive UTC (SQLite has no tz) and returns aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):  # noqa: ANN001, ANN201
        if value is None:
            return None
        if value.tzinfo is None:
            return value
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect):  # noqa: ANN001, ANN201
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcDateTime()}


class Household(Base):
    __tablename__ = "households"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    staples_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    llm_cleanup: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String, default="", server_default="")
    household_id: Mapped[str | None] = mapped_column(ForeignKey("households.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Invite(Base):
    __tablename__ = "invites"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    household_id: Mapped[str] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class LoginToken(Base):
    __tablename__ = "login_tokens"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[str] = mapped_column(String, index=True)
    code_hash: Mapped[str] = mapped_column(String)
    link_token_hash: Mapped[str] = mapped_column(String, index=True)
    # Hash of the secret login_id returned by auth/start (app sign-ins): `auth/resend` finds the sign-in by it. Every
    # email of one sign-in (the first and each resend) shares it.
    login_id_hash: Mapped[str | None] = mapped_column(String, index=True)
    invite_code: Mapped[str | None] = mapped_column(String)
    # The pending browser request this sign-in belongs to: an `oauth_requests` id (OAuth) or a `connect_requests` id
    # (`/connect`). Null for app sign-ins.
    oauth_request_id: Mapped[str | None] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    approved_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class LoginFailure(Base):
    """A wrong sign-in code for `email` (counted across all its login rows; see `AuthService.MAX_FAILURES_PER_DAY`)."""

    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String, index=True)
    created_at: Mapped[datetime]


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String, unique=True)
    kind: Mapped[str] = mapped_column(String)  # app | pat | oauth
    name: Mapped[str] = mapped_column(String, default="", server_default="")
    client_id: Mapped[str | None] = mapped_column(String)
    scopes: Mapped[str] = mapped_column(String, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class OAuthClient(Base):
    __tablename__ = "oauth_clients"

    client_id: Mapped[str] = mapped_column(String, primary_key=True)
    client_name: Mapped[str] = mapped_column(String, default="", server_default="")
    redirect_uris_json: Mapped[str] = mapped_column(Text)
    # Trimmed RFC 7591 record: redirect URIs, grant/response types, auth method and the SHA-256 of the client secret
    # (never the secret itself); see `oauth/provider.py: stored_client_record`.
    client_info_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class OAuthCode(Base):
    __tablename__ = "oauth_codes"

    code_hash: Mapped[str] = mapped_column(String, primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("oauth_clients.client_id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    code_challenge: Mapped[str] = mapped_column(String)
    redirect_uri: Mapped[str] = mapped_column(String)
    redirect_uri_provided_explicitly: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    resource: Mapped[str | None] = mapped_column(String)
    scopes: Mapped[str] = mapped_column(String, default="", server_default="")
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class OAuthRequest(Base):
    """A pending /authorize request while the user signs in by email and consents in the browser."""

    __tablename__ = "oauth_requests"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("oauth_clients.client_id", ondelete="CASCADE"))
    params_json: Mapped[str] = mapped_column(Text)
    # Hash of the random cookie of the browser driving the flow.
    browser_hash: Mapped[str | None] = mapped_column(String)
    email: Mapped[str | None] = mapped_column(String)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ConnectRequest(Base):
    """A pending `/connect` flow (email sign-in in the browser, then a personal access token for an agent)."""

    __tablename__ = "connect_requests"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # Hash of the random cookie of the browser driving the flow.
    browser_hash: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class OAuthRefreshToken(Base):
    __tablename__ = "oauth_refresh_tokens"

    token_hash: Mapped[str] = mapped_column(String, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    replaced_by: Mapped[str | None] = mapped_column(String)


class Group(Base):
    __tablename__ = "groups"
    __table_args__ = (Index("ix_groups_household", "household_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    household_id: Mapped[str] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    position: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String, default="manual", server_default="manual")
    source_url: Mapped[str | None] = mapped_column(String)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (Index("ix_items_household_group", "household_id", "group_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    household_id: Mapped[str] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"))
    group_id: Mapped[str | None] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(String)
    note: Mapped[str | None] = mapped_column(String)
    position: Mapped[float] = mapped_column(Float)
    checked_at: Mapped[datetime | None]
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class OpLog(Base):
    """Idempotency log of applied client ops (pruned after 30 days)."""

    __tablename__ = "ops"
    __table_args__ = (Index("ix_ops_household_applied", "household_id", "applied_at"),)

    op_id: Mapped[str] = mapped_column(String, primary_key=True)
    household_id: Mapped[str] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String)
    payload_json: Mapped[str] = mapped_column(Text)
    applied_at: Mapped[datetime] = mapped_column(default=utcnow)
