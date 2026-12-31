"""Admin console: invites without a user, last sign-in, per-user preferences

Revision ID: c19fe8cfc34a
Revises: 1a0da0407b1e
Create Date: 2026-12-06

An invite names no user until someone redeems it, so user_tokens.user_id becomes nullable and a
CHECK keeps every other kind (reset) tied to a user. users gains last_login_at (set at sign-in)
and preferences (per-user settings, jsonb).

Additive for boot: no env read, no backend import, no row rewritten. Every statement is idempotent
(IF NOT EXISTS, DROP ... IF EXISTS, DROP NOT NULL), so it is safe on a fresh DB and on every
container start. The owner's last_login_at stays NULL until their next sign-in.

downgrade() is one-way for data: it deletes invites that were never spent (they have no user),
because user_id goes back to NOT NULL. Spent invites and reset links keep their user.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c19fe8cfc34a"
down_revision: Union[str, None] = "1a0da0407b1e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at timestamptz, "
        "ADD COLUMN IF NOT EXISTS preferences jsonb NOT NULL DEFAULT '{}'::jsonb"
    )
    op.execute("ALTER TABLE user_tokens ALTER COLUMN user_id DROP NOT NULL")
    op.execute("ALTER TABLE user_tokens DROP CONSTRAINT IF EXISTS ck_user_tokens_user")
    op.execute(
        "ALTER TABLE user_tokens ADD CONSTRAINT ck_user_tokens_user "
        "CHECK (kind = 'invite' OR user_id IS NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_tokens WHERE user_id IS NULL")
    op.execute("ALTER TABLE user_tokens DROP CONSTRAINT IF EXISTS ck_user_tokens_user")
    op.execute("ALTER TABLE user_tokens ALTER COLUMN user_id SET NOT NULL")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS preferences, DROP COLUMN IF EXISTS last_login_at")
