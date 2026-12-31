"""Setup walkthrough state on the users row (Phase 52)

Revision ID: 7f3b9a52d0c4
Revises: c19fe8cfc34a
Create Date: 2026-12-26

users gains onboarding_state (current step, skipped steps, put off) and onboarded_at (when setup
was finished). Users who already own an account or a platform are marked done, so they never see
the walkthrough; everyone else, including the admin of a fresh install, starts open.

Safe on boot with no arming flag: the UPDATE fills only the new column, and only where it is NULL.
No env read, no backend import, idempotent DDL.

downgrade() drops both columns, so saved setup progress is lost.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "7f3b9a52d0c4"
down_revision: Union[str, None] = "c19fe8cfc34a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_state jsonb NOT NULL DEFAULT '{}'::jsonb, "
        "ADD COLUMN IF NOT EXISTS onboarded_at timestamptz"
    )
    op.execute(
        "UPDATE users u SET onboarded_at = now() WHERE u.onboarded_at IS NULL AND ("
        "EXISTS (SELECT 1 FROM accounts a WHERE a.owner_user_id = u.id) OR "
        "EXISTS (SELECT 1 FROM platforms p WHERE p.owner_user_id = u.id))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS onboarded_at, DROP COLUMN IF EXISTS onboarding_state")
