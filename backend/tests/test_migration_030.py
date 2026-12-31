"""Tests for migration 030 (users.onboarding_state, users.onboarded_at and the D-02 backfill).

Runs against a per-process scratch DB `monai_test_mig030_<token>`, created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic.
"""
import os
import secrets

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.tests.test_migration_027 import _cfg, _scalar
from backend.tests.test_migration_029 import _column

PRE_030 = "c19fe8cfc34a"
SCRATCH_DB = f"monai_test_mig030_{secrets.token_hex(4)}"  # per-process: concurrent runs must not FORCE-drop each other
MARKED = "SELECT count(*) FROM users WHERE onboarded_at IS NOT NULL"


def _rev_030(cfg) -> str:
    """The revision that follows PRE_030, or "head" while none exists (RED fails on an assertion)."""
    from alembic.script import ScriptDirectory

    for script in ScriptDirectory.from_config(cfg).walk_revisions():
        if script.down_revision == PRE_030:
            return script.revision
    return "head"


@pytest.fixture()
def scratch_url(monkeypatch):
    monkeypatch.setattr("logging.config.fileConfig", lambda *a, **k: None)
    monkeypatch.delenv("MONAI_ADMIN_USERNAME", raising=False)
    base = make_url(os.environ["DATABASE_URL"])
    assert base.database != "monai" and SCRATCH_DB != "monai"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
        yield base.set(database=SCRATCH_DB).render_as_string(hide_password=False)
    finally:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        admin.dispose()


def _seed(engine) -> dict:
    """Four synthetic users: owns only an account, owns only a platform, owns nothing, only a member."""
    with engine.begin() as c:
        ids = {
            k: c.execute(text("INSERT INTO users (username) VALUES (:u) RETURNING id"), {"u": f"zz52mig{k}"}).scalar_one()
            for k in ("account", "platform", "nothing", "member")
        }
        aid = c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                 "VALUES ('zz52 savings', 'liquid', 'IDR', :o) RETURNING id"), {"o": ids["account"]}).scalar_one()
        c.execute(text("INSERT INTO platforms (name, owner_user_id) VALUES ('zz52 broker', :o)"), {"o": ids["platform"]})
        c.execute(text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                  {"a": aid, "u": ids["member"]})
    return ids


def test_backfill_marks_only_owners_of_an_account_or_a_platform(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_030)
    engine = create_engine(scratch_url)
    try:
        assert _column(engine, "users", "onboarding_state") is None and _column(engine, "users", "onboarded_at") is None
        ids = _seed(engine)
        command.upgrade(cfg, _rev_030(cfg))

        assert _column(engine, "users", "onboarding_state") == ("jsonb", "NO")
        assert _column(engine, "users", "onboarded_at") == ("timestamp with time zone", "YES")
        marked = {
            k: _scalar(engine, "SELECT onboarded_at IS NOT NULL FROM users WHERE id = :i", i=i) for k, i in ids.items()
        }
        assert marked == {"account": True, "platform": True, "nothing": False, "member": False}
        assert _scalar(engine, "SELECT count(*) FROM users WHERE onboarding_state <> CAST('{}' AS jsonb)") == 0
    finally:
        engine.dispose()


def test_fresh_database_marks_nobody(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, "head")
    engine = create_engine(scratch_url)
    try:
        assert _column(engine, "users", "onboarded_at") == ("timestamp with time zone", "YES")
        assert _scalar(engine, "SELECT count(*) FROM users WHERE is_admin") == 1
        assert _scalar(engine, MARKED) == 0
    finally:
        engine.dispose()


def test_second_run_keeps_the_first_date(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_030)
    engine = create_engine(scratch_url)
    try:
        ids = _seed(engine)
        rev = _rev_030(cfg)
        command.upgrade(cfg, rev)
        assert _column(engine, "users", "onboarded_at") is not None
        with engine.begin() as c:
            c.execute(text("UPDATE users SET onboarded_at = '2000-01-01T00:00:00Z' WHERE id = :i"), {"i": ids["account"]})
        command.stamp(cfg, PRE_030)  # forget the revision so the SQL itself runs a second time
        command.upgrade(cfg, rev)
        assert _scalar(engine, "SELECT extract(year FROM onboarded_at) FROM users WHERE id = :i",
                       i=ids["account"]) == 2000
        assert _scalar(engine, MARKED) == 2
    finally:
        engine.dispose()


def test_downgrade_removes_both_columns(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, _rev_030(cfg))
    engine = create_engine(scratch_url)
    try:
        assert _column(engine, "users", "onboarding_state") is not None
        command.downgrade(cfg, PRE_030)
        assert _column(engine, "users", "onboarding_state") is None and _column(engine, "users", "onboarded_at") is None
    finally:
        engine.dispose()
