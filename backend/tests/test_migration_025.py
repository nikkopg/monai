"""Tests for migration 025 (users, sessions, user_tokens, account_members, one admin row).

Runs against a per-process scratch DB `monai_test_mig025_<token>`, created and dropped on the same
server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are synthetic.
"""
import os
import re
import secrets
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = REPO_ROOT / "alembic" / "versions" / "025_users_and_sessions.py"
PRE_025 = "e3a9c14b7d52"
REV_025 = "5b1f8d3a6c92"
SCRATCH_DB = f"monai_test_mig025_{secrets.token_hex(4)}"  # per-process: concurrent runs must not FORCE-drop each other
NEW_TABLES = {"users", "sessions", "user_tokens", "account_members"}

COUNTS_SQL = text(
    "SELECT table_name, (xpath('/row/c/text()', query_to_xml("
    "format('select count(*) as c from %I.%I', table_schema, table_name), "
    "false, true, '')))[1]::text::bigint AS n "
    "FROM information_schema.tables "
    "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1"
)


def _counts(engine) -> dict[str, int]:
    with engine.connect() as c:
        return {name: n for name, n in c.execute(COUNTS_SQL)}


def _cfg(url: str):
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.attributes["sqlalchemy.url"] = url  # raw string, never str(URL)
    return cfg, command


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


def _scalar(engine, sql: str, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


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
        assert _scalar(engine, "SELECT current_database()") == SCRATCH_DB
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


def test_025_imports_nothing_from_backend():
    src = MIGRATION_PATH.read_text()
    assert not re.search(r"^\s*(from|import)\s+backend\b", src, re.MULTILINE)
    assert f'"{PRE_025}"' in src and f'"{REV_025}"' in src
