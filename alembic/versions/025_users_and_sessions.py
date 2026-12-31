"""Users and sessions: users, sessions, user_tokens, account_members, one admin row

Revision ID: 5b1f8d3a6c92
Revises: e3a9c14b7d52
Create Date: 2026-11-27

Additive: it creates four new tables and inserts exactly one users row (the admin, with a
NULL password_hash). It touches no existing table, reads only MONAI_ADMIN_USERNAME (validated
against ^[A-Za-z0-9._-]{1,64}$, falling back to 'admin' with a warning, never raising) and
imports nothing from backend.*, so it cannot abort boot (`backend/entrypoint.sh` runs
`alembic upgrade head` on every start). The seed is guarded by WHERE NOT EXISTS, so a re-run
adds nothing, and a partial unique index keeps the table to a single admin.

downgrade(): drops account_members, user_tokens, sessions, users, in that order.
"""
import logging
import os
import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "5b1f8d3a6c92"
down_revision: Union[str, None] = "e3a9c14b7d52"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _admin_username() -> str:
    raw = os.environ.get("MONAI_ADMIN_USERNAME", "admin")
    if _USERNAME_RE.fullmatch(raw):
        return raw
    log.warning("MONAI_ADMIN_USERNAME is not [A-Za-z0-9._-]{1,64}; seeding the admin as 'admin'")
    return "admin"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("username ~ '^[A-Za-z0-9._-]{1,64}$'", name="ck_users_username_format"),
    )
    op.execute("CREATE UNIQUE INDEX uq_users_username_lower ON users (lower(username))")
    op.execute("CREATE UNIQUE INDEX uq_users_single_admin ON users ((true)) WHERE is_admin")

    op.create_table(
        "sessions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "user_tokens",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('invite','reset')", name="ck_user_tokens_kind"),
    )

    op.create_table(
        "account_members",
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("account_id", "user_id"),
    )

    op.get_bind().execute(
        sa.text(
            "INSERT INTO users (username, is_admin) "
            "SELECT :u, true WHERE NOT EXISTS (SELECT 1 FROM users WHERE is_admin)"
        ),
        {"u": _admin_username()},
    )


def downgrade() -> None:
    op.drop_table("account_members")
    op.drop_table("user_tokens")
    op.drop_table("sessions")
    op.drop_table("users")
