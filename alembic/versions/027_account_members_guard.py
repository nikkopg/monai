"""Membership guards: only a liquid account is shared, and never with its owner

Revision ID: 0ad20b703fe9
Revises: a78c8bde2f26
Create Date: 2026-12-03

Two trigger functions back the sharing rule in the database. The app checks first and answers
in plain words; this is the backstop for a path that skips the app.

  account_members_guard()  BEFORE INSERT OR UPDATE on account_members: refuses a membership on
                           an account whose type is not 'liquid', and one for the account's owner.
  accounts_member_guard()  BEFORE UPDATE OF type, owner_user_id on accounts: while the account has
                           members, refuses a type other than 'liquid' and an owner who is one
                           of the members.

Both raise with ERRCODE check_violation and a message that names no data. This migration reads
and changes no row: it only creates and drops functions and triggers, so it needs no arming flag
and can run on every container start. A rerun replaces the functions and triggers with themselves.

downgrade(): drops both triggers, then both functions.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0ad20b703fe9"
down_revision: Union[str, None] = "a78c8bde2f26"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MEMBERS_GUARD = """
CREATE OR REPLACE FUNCTION account_members_guard() RETURNS trigger AS $$
DECLARE
  a_type text;
  a_owner integer;
BEGIN
  SELECT type, owner_user_id INTO a_type, a_owner FROM accounts WHERE id = NEW.account_id;
  IF NOT FOUND THEN
    RETURN NEW;  -- the foreign key answers for a missing account
  END IF;
  IF a_type IS DISTINCT FROM 'liquid' THEN
    RAISE EXCEPTION 'only a liquid account can be shared' USING ERRCODE = 'check_violation';
  END IF;
  IF a_owner = NEW.user_id THEN
    RAISE EXCEPTION 'the owner is not a member of their own account' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$ LANGUAGE plpgsql
"""

_ACCOUNTS_GUARD = """
CREATE OR REPLACE FUNCTION accounts_member_guard() RETURNS trigger AS $$
BEGIN
  IF NEW.type IS DISTINCT FROM 'liquid'
     AND EXISTS (SELECT 1 FROM account_members WHERE account_id = NEW.id) THEN
    RAISE EXCEPTION 'a shared account has to stay a liquid account' USING ERRCODE = 'check_violation';
  END IF;
  IF EXISTS (SELECT 1 FROM account_members WHERE account_id = NEW.id AND user_id = NEW.owner_user_id) THEN
    RAISE EXCEPTION 'a member of a shared account cannot become its owner' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.execute(_MEMBERS_GUARD)
    op.execute("DROP TRIGGER IF EXISTS trg_account_members_guard ON account_members")
    op.execute(
        "CREATE TRIGGER trg_account_members_guard BEFORE INSERT OR UPDATE ON account_members "
        "FOR EACH ROW EXECUTE FUNCTION account_members_guard()"
    )
    op.execute(_ACCOUNTS_GUARD)
    op.execute("DROP TRIGGER IF EXISTS trg_accounts_member_guard ON accounts")
    op.execute(
        "CREATE TRIGGER trg_accounts_member_guard BEFORE UPDATE OF type, owner_user_id ON accounts "
        "FOR EACH ROW EXECUTE FUNCTION accounts_member_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_accounts_member_guard ON accounts")
    op.execute("DROP TRIGGER IF EXISTS trg_account_members_guard ON account_members")
    op.execute("DROP FUNCTION IF EXISTS accounts_member_guard()")
    op.execute("DROP FUNCTION IF EXISTS account_members_guard()")
