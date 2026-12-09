"""Hardening: persisted failed sign-in codes; OAuth client records trimmed, with hashed client secrets.

Revision ID: 0003
Revises: 0002
"""

import hashlib
import json

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Fields kept from an RFC 7591 registration (see `oauth/provider.py: stored_client_record`).
_KEPT = (
    "client_id",
    "client_id_issued_at",
    "redirect_uris",
    "grant_types",
    "response_types",
    "token_endpoint_auth_method",
)


def _trim(info: dict) -> dict:
    record = {k: info[k] for k in _KEPT if k in info}
    record["client_name"] = str(info.get("client_name") or "")[:200]
    secret = info.get("client_secret")
    if isinstance(secret, str) and secret:
        record["client_secret_hash"] = hashlib.sha256(secret.encode()).hexdigest()
    elif info.get("client_secret_hash"):
        record["client_secret_hash"] = info["client_secret_hash"]
    return record


def upgrade() -> None:
    op.create_table(
        "login_failures",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("login_failures", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_login_failures_email"), ["email"], unique=False)

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT client_id, client_info_json FROM oauth_clients")).all()
    for client_id, info_json in rows:
        if not info_json:
            continue
        try:
            info = json.loads(info_json)
        except ValueError:
            continue
        if not isinstance(info, dict):
            continue
        bind.execute(
            sa.text("UPDATE oauth_clients SET client_info_json = :info WHERE client_id = :id"),
            {"info": json.dumps(_trim(info)), "id": client_id},
        )


def downgrade() -> None:
    with op.batch_alter_table("login_failures", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_login_failures_email"))
    op.drop_table("login_failures")
