"""OAuth authorization server: client records, pending authorize requests.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("oauth_clients", schema=None) as batch_op:
        batch_op.add_column(sa.Column("client_info_json", sa.Text(), nullable=True))
    with op.batch_alter_table("oauth_codes", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("redirect_uri_provided_explicitly", sa.Boolean(), server_default="1", nullable=False)
        )
    op.create_table(
        "oauth_requests",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("params_json", sa.Text(), nullable=False),
        sa.Column("browser_hash", sa.String(), nullable=True),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["oauth_clients.client_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("oauth_requests")
    with op.batch_alter_table("oauth_codes", schema=None) as batch_op:
        batch_op.drop_column("redirect_uri_provided_explicitly")
    with op.batch_alter_table("oauth_clients", schema=None) as batch_op:
        batch_op.drop_column("client_info_json")
