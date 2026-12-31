"""Tests for migration 025 (users, sessions, user_tokens, account_members, one admin row).

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the same
server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are synthetic.
"""
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from backend.tests.migration_helpers import _cfg, _counts, _scalar, default_admin, scratch_url

pytestmark = pytest.mark.usefixtures("default_admin")
PRE_025 = "e3a9c14b7d52"
REV_025 = "5b1f8d3a6c92"
NEW_TABLES = {"users", "sessions", "user_tokens", "account_members"}


def _tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _users(engine):
    with engine.connect() as c:
        return c.execute(text("SELECT username, password_hash, is_admin FROM users")).all()


def _rejected(engine, sql: str, **p):
    with pytest.raises(IntegrityError):
        with engine.begin() as c:
            c.execute(text(sql), p)


def test_025_upgrade_adds_tables_and_one_admin(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_025)
    engine = create_engine(scratch_url)
    try:
        assert _scalar(engine, "SELECT current_database()") == make_url(scratch_url).database
        assert not NEW_TABLES & _tables(engine)
        before = _counts(engine)
        command.upgrade(cfg, REV_025)
        assert _scalar(engine, "SELECT version_num FROM alembic_version") == REV_025
        assert NEW_TABLES <= _tables(engine)
        after = _counts(engine)
        assert {k: v for k, v in after.items() if k not in NEW_TABLES} == before
        assert [tuple(r) for r in _users(engine)] == [("admin", None, True)]
    finally:
        engine.dispose()


def test_025_constraints(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, REV_025)
    engine = create_engine(scratch_url)
    try:
        _rejected(engine, "INSERT INTO users (username, is_admin) VALUES ('second', true)")
        _rejected(engine, "INSERT INTO users (username) VALUES ('ADMIN')")
        _rejected(engine, "INSERT INTO users (username) VALUES ('a b')")
        with engine.begin() as c:
            uid = c.execute(text("INSERT INTO users (username) VALUES ('sam') RETURNING id")).scalar_one()
        _rejected(
            engine,
            "INSERT INTO user_tokens (user_id, kind, token_hash, expires_at) VALUES (:u, 'other', 'h1', now())",
            u=uid,
        )
        with engine.begin() as c:
            c.execute(
                text("INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (:u, 'h2', now() + interval '1 hour')"),
                {"u": uid},
            )
            assert c.execute(text("SELECT count(*) FROM sessions WHERE user_id = :u"), {"u": uid}).scalar() == 1
            c.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
            assert c.execute(text("SELECT count(*) FROM sessions WHERE user_id = :u"), {"u": uid}).scalar() == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize("value,expected", [("alex", "alex"), ("bad name!", "admin")])
def test_025_admin_username_from_env(scratch_url, monkeypatch, value, expected):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_025)
    monkeypatch.setenv("MONAI_ADMIN_USERNAME", value)
    command.upgrade(cfg, REV_025)  # an invalid value falls back with a warning, never raises
    engine = create_engine(scratch_url)
    try:
        assert [tuple(r) for r in _users(engine)] == [(expected, None, True)]
        command.downgrade(cfg, PRE_025)
        command.upgrade(cfg, REV_025)
        assert [tuple(r) for r in _users(engine)] == [(expected, None, True)]
    finally:
        engine.dispose()


def test_025_downgrade_removes_tables(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_025)
    engine = create_engine(scratch_url)
    try:
        before = _counts(engine)
        command.upgrade(cfg, REV_025)
        command.downgrade(cfg, PRE_025)
        assert not NEW_TABLES & _tables(engine)
        assert _counts(engine) == before
        assert _scalar(engine, "SELECT version_num FROM alembic_version") == PRE_025
    finally:
        engine.dispose()
