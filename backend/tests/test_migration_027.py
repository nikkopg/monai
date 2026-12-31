"""Tests for migration 027 (the account_members triggers: liquid accounts only, never the owner).

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic.
"""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend.tests.migration_helpers import _cfg, _rev_after, _scalar, default_admin, scratch_url

pytestmark = pytest.mark.usefixtures("default_admin")
PRE_027 = "a78c8bde2f26"
CHECK_VIOLATION = "23514"  # SQLSTATE of ERRCODE 'check_violation'
TRIGGERS = ("trg_account_members_guard", "trg_accounts_member_guard")
FUNCTIONS = ("account_members_guard", "accounts_member_guard")


def _names(engine, table: str, column: str, names) -> int:
    return _scalar(engine, f"SELECT count(*) FROM {table} WHERE {column} = ANY(:n)", n=list(names))


def _seed(engine) -> dict:
    """Two synthetic users and, for user 1, a liquid and an investment account."""
    with engine.begin() as c:
        u1, u2 = (
            c.execute(text("INSERT INTO users (username) VALUES (:u) RETURNING id"), {"u": f"zz49mig{i}"}).scalar_one()
            for i in (1, 2)
        )
        acct = text("INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, :t, 'IDR', :o) RETURNING id")
        liquid = c.execute(acct, {"n": "zz49 liquid", "t": "liquid", "o": u1}).scalar_one()
        invest = c.execute(acct, {"n": "zz49 invest", "t": "investment", "o": u1}).scalar_one()
    return {"u1": u1, "u2": u2, "liquid": liquid, "invest": invest}


def _refused(engine, sql: str, **p) -> None:
    with pytest.raises(DBAPIError) as e:
        with engine.begin() as c:
            c.execute(text(sql), p)
    assert getattr(e.value.orig, "sqlstate", None) == CHECK_VIOLATION, f"expected check_violation: {e.value.orig}"


ADD_MEMBER = "INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"


def test_membership_refused_on_investment_and_for_the_owner(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_027)
    engine = create_engine(scratch_url)
    try:
        s = _seed(engine)
        command.upgrade(cfg, _rev_after(cfg, PRE_027))
        _refused(engine, ADD_MEMBER, a=s["invest"], u=s["u2"])
        _refused(engine, ADD_MEMBER, a=s["liquid"], u=s["u1"])
        with engine.begin() as c:
            c.execute(text(ADD_MEMBER), {"a": s["liquid"], "u": s["u2"]})
        assert _scalar(engine, "SELECT count(*) FROM account_members") == 1
    finally:
        engine.dispose()


def test_type_and_owner_change_refused_while_shared_rename_allowed(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_027)
    engine = create_engine(scratch_url)
    try:
        s = _seed(engine)
        command.upgrade(cfg, _rev_after(cfg, PRE_027))
        with engine.begin() as c:
            c.execute(text(ADD_MEMBER), {"a": s["liquid"], "u": s["u2"]})
        _refused(engine, "UPDATE accounts SET type = 'investment' WHERE id = :a", a=s["liquid"])
        _refused(engine, "UPDATE accounts SET owner_user_id = :u WHERE id = :a", a=s["liquid"], u=s["u2"])
        with engine.begin() as c:
            c.execute(text("UPDATE accounts SET name = 'zz49 renamed' WHERE id = :a"), {"a": s["liquid"]})
            # an unshared investment account keeps its freedom
            c.execute(text("UPDATE accounts SET type = 'liquid' WHERE id = :a"), {"a": s["invest"]})
        assert _scalar(engine, "SELECT name FROM accounts WHERE id = :a", a=s["liquid"]) == "zz49 renamed"
    finally:
        engine.dispose()


def test_rerun_is_a_noop_and_downgrade_removes_both_guards(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_027)
    engine = create_engine(scratch_url)
    try:
        s = _seed(engine)
        rev = _rev_after(cfg, PRE_027)
        command.upgrade(cfg, rev)
        command.stamp(cfg, PRE_027)  # forget the revision so the SQL itself runs a second time
        command.upgrade(cfg, rev)  # a rerun must not raise or change anything
        assert _names(engine, "pg_trigger", "tgname", TRIGGERS) == 2
        assert _names(engine, "pg_proc", "proname", FUNCTIONS) == 2
        command.downgrade(cfg, PRE_027)
        assert _names(engine, "pg_trigger", "tgname", TRIGGERS) == 0
        assert _names(engine, "pg_proc", "proname", FUNCTIONS) == 0
        with engine.begin() as c:  # the rule is off again: an owner row is accepted
            c.execute(text(ADD_MEMBER), {"a": s["invest"], "u": s["u2"]})
    finally:
        engine.dispose()
