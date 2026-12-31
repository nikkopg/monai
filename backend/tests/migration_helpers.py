"""Shared helpers for the migration tests: throwaway scratch databases and schema lookups.

Scratch databases live on the same server as the live `monai`, so every CREATE and DROP goes
through `_checked`, which refuses any name `scratch_database` could not have made itself.
"""
import os
import re
import secrets
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRATCH_PREFIX = "monai_test_scratch_"
COUNTS_SQL = text(
    "SELECT table_name, (xpath('/row/c/text()', query_to_xml("
    "format('select count(*) as c from %I.%I', table_schema, table_name), "
    "false, true, '')))[1]::text::bigint AS n "
    "FROM information_schema.tables "
    "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1"
)


def _checked(name: str) -> str:
    """`name`, or ValueError unless it is the scratch prefix, a tag and a random suffix."""
    if name == "monai" or not re.fullmatch(SCRATCH_PREFIX + r"[a-z0-9]+_[0-9a-f]{8}", name):
        raise ValueError(f"refusing to create or drop {name!r}: not a scratch database name")
    return name


def _create_database(admin, name: str) -> None:
    sql = text(f'CREATE DATABASE "{_checked(name)}"')
    with admin.connect() as c:
        c.execute(sql)


def _drop_database(admin, name: str) -> None:
    sql = text(f'DROP DATABASE IF EXISTS "{_checked(name)}" WITH (FORCE)')
    with admin.connect() as c:
        c.execute(sql)


@contextmanager
def scratch_database(tag: str):
    """Yield the URL of a new empty database, dropped on exit even when the test fails.

    The suffix is random per database: concurrent runs must not FORCE-drop each other.
    """
    base = make_url(os.environ["DATABASE_URL"])
    assert base.database != "monai"
    name = f"{SCRATCH_PREFIX}{tag}_{secrets.token_hex(4)}"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        # Outside the inner try: if CREATE fails, the database is not ours to drop.
        _create_database(admin, name)
        try:
            with pytest.MonkeyPatch.context() as mp:
                # alembic/env.py calls logging.config.fileConfig, which disables every
                # existing logger and would break caplog tests that run later; no-op it.
                mp.setattr("logging.config.fileConfig", lambda *a, **k: None)
                yield base.set(database=name).render_as_string(hide_password=False)
        finally:
            _drop_database(admin, name)
    finally:
        admin.dispose()


@pytest.fixture()
def scratch_url(request):
    with scratch_database(f"mig{request.module.__name__[-3:]}") as url:
        yield url


@pytest.fixture()
def default_admin(monkeypatch):
    """Migration 025 names the admin from this variable; files that opt in start without it."""
    monkeypatch.delenv("MONAI_ADMIN_USERNAME", raising=False)


def _cfg(url: str):
    # conftest already put the real alembic package in sys.modules
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.attributes["sqlalchemy.url"] = url  # raw string, never str(URL)
    return cfg, command


def _rev_after(cfg, previous: str) -> str:
    """The revision that follows `previous`, or "head" while none exists (RED fails on an assertion)."""
    from alembic.script import ScriptDirectory

    for script in ScriptDirectory.from_config(cfg).walk_revisions():
        if script.down_revision == previous:
            return script.revision
    return "head"


def _counts(engine) -> dict[str, int]:
    with engine.connect() as c:
        return {name: n for name, n in c.execute(COUNTS_SQL)}


def _scalar(engine, sql: str, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def _columns(engine, table: str) -> list[str]:
    with engine.connect() as c:
        return [
            r[0]
            for r in c.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t ORDER BY ordinal_position"
                ),
                {"t": table},
            )
        ]


def _column(engine, table: str, column: str):
    """(data_type, is_nullable), or None when the column does not exist."""
    with engine.connect() as c:
        row = c.execute(
            text("SELECT data_type, is_nullable FROM information_schema.columns "
                 "WHERE table_name = :t AND column_name = :c"), {"t": table, "c": column}).first()
    return None if row is None else tuple(row)


def _has_table(engine, name: str) -> bool:
    return bool(_scalar(engine, "SELECT count(*) FROM information_schema.tables WHERE table_name = :n", n=name))


def _has_column(engine, table: str, column: str) -> bool:
    return column in _columns(engine, table)


def _has_index(engine, name: str) -> bool:
    return bool(_scalar(engine, "SELECT count(*) FROM pg_indexes WHERE indexname = :n", n=name))
