"""Tests for migration 029 (invite rows without a user, users.last_login_at, users.preferences).

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic.
"""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend.tests.migration_helpers import _cfg, _column, _rev_after, _scalar, default_admin, scratch_url

pytestmark = pytest.mark.usefixtures("default_admin")
PRE_029 = "1a0da0407b1e"
CHECK_VIOLATION = "23514"  # SQLSTATE of ERRCODE 'check_violation'


def _check_exists(engine) -> int:
    return _scalar(engine, "SELECT count(*) FROM pg_constraint "
                           "WHERE conname = 'ck_user_tokens_user' AND conrelid = 'user_tokens'::regclass")


def test_nullable_invite_user_and_new_user_columns_round_trip(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_029)
    engine = create_engine(scratch_url)
    try:
        assert _column(engine, "user_tokens", "user_id") == ("integer", "NO")
        assert _column(engine, "users", "last_login_at") is None and _column(engine, "users", "preferences") is None
        with engine.begin() as c:
            uid = c.execute(text("INSERT INTO users (username) VALUES ('zz51mig') RETURNING id")).scalar_one()
        command.upgrade(cfg, _rev_after(cfg, PRE_029))

        assert _column(engine, "user_tokens", "user_id") == ("integer", "YES")
        assert _check_exists(engine) == 1
        with pytest.raises(DBAPIError) as refused:  # a reset link must name its user
            with engine.begin() as c:
                c.execute(text("INSERT INTO user_tokens (user_id, kind, token_hash, expires_at) "
                               "VALUES (NULL, 'reset', 'zz51-mig-reset-null', now() + interval '1 hour')"))
        assert refused.value.orig.sqlstate == CHECK_VIOLATION
        with engine.begin() as c:  # an invite has no user until it is spent
            c.execute(text("INSERT INTO user_tokens (user_id, kind, token_hash, expires_at) "
                           "VALUES (NULL, 'invite', 'zz51-mig-invite-null', now() + interval '1 hour')"))
        assert _scalar(engine, "SELECT count(*) FROM user_tokens WHERE user_id IS NULL") == 1

        assert _column(engine, "users", "last_login_at") == ("timestamp with time zone", "YES")
        assert _scalar(engine, "SELECT last_login_at IS NULL FROM users WHERE id = :i", i=uid) is True
        assert _column(engine, "users", "preferences") == ("jsonb", "NO")
        assert _scalar(engine, "SELECT preferences = CAST('{}' AS jsonb) FROM users WHERE id = :i", i=uid) is True

        with engine.begin() as c:  # rows that belong to a user must survive the downgrade
            for kind, h in (("reset", "zz51-mig-reset"), ("invite", "zz51-mig-invite-spent")):
                c.execute(text("INSERT INTO user_tokens (user_id, kind, token_hash, expires_at) "
                               "VALUES (:u, :k, :h, now() + interval '1 hour')"), {"u": uid, "k": kind, "h": h})
        command.downgrade(cfg, PRE_029)

        assert _column(engine, "user_tokens", "user_id") == ("integer", "NO")
        assert _check_exists(engine) == 0
        assert _column(engine, "users", "last_login_at") is None and _column(engine, "users", "preferences") is None
        assert _scalar(engine, "SELECT count(*) FROM user_tokens") == 2
        assert _scalar(engine, "SELECT count(*) FROM users WHERE username = 'zz51mig'") == 1
    finally:
        engine.dispose()
