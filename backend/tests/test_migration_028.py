"""Tests for migration 028 (transactions.proposal_id: additive, nullable, no foreign key).

Runs against a per-process scratch DB `monai_test_mig028_<token>`, created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic.
"""
import os
import secrets

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.tests.test_migration_027 import _cfg, _scalar

PRE_028 = "0ad20b703fe9"
SCRATCH_DB = f"monai_test_mig028_{secrets.token_hex(4)}"  # per-process: concurrent runs must not FORCE-drop each other
COLUMN = ("SELECT data_type, is_nullable FROM information_schema.columns "
          "WHERE table_name = 'transactions' AND column_name = 'proposal_id'")


def _rev_028(cfg) -> str:
    """The revision that follows PRE_028, or "head" while none exists (RED fails on an assertion)."""
    from alembic.script import ScriptDirectory

    for script in ScriptDirectory.from_config(cfg).walk_revisions():
        if script.down_revision == PRE_028:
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


def _column(engine):
    with engine.connect() as c:
        return c.execute(text(COLUMN)).first()


def _views_carry_column(engine) -> tuple[bool, bool]:
    """Whether (transactions_idr, cashflow_transactions) exist and carry proposal_id."""
    out = []
    for view in ("transactions_idr", "cashflow_transactions"):
        cols = {r[0] for r in engine.connect().execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = :v"), {"v": view})}
        assert "date" in cols, f"{view} is missing"
        out.append("proposal_id" in cols)
    return tuple(out)


def test_adds_nullable_uuid_without_fk_and_round_trips(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_028)
    engine = create_engine(scratch_url)
    try:
        assert _column(engine) is None
        with engine.begin() as c:
            u = c.execute(text("INSERT INTO users (username) VALUES ('zz50mig') RETURNING id")).scalar_one()
            a = c.execute(text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                               "VALUES ('zz50 liquid', 'liquid', 'IDR', :o) RETURNING id"), {"o": u}).scalar_one()
            c.execute(text("INSERT INTO transactions (date, amount, currency, account_id, is_transfer) "
                           "VALUES ('1995-01-01', 100, 'IDR', :a, false)"), {"a": a})
        rev = _rev_028(cfg)
        command.upgrade(cfg, rev)
        assert tuple(_column(engine)) == ("uuid", "YES")
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE proposal_id IS NULL") == 1
        assert _views_carry_column(engine) == (True, True)
        assert _scalar(engine, "SELECT count(*) FROM information_schema.table_constraints tc "
                               "JOIN information_schema.key_column_usage k USING (constraint_name, table_name) "
                               "WHERE tc.table_name = 'transactions' AND k.column_name = 'proposal_id'") == 0
        command.downgrade(cfg, PRE_028)
        assert _column(engine) is None
        assert _views_carry_column(engine) == (False, False)  # the views come back, without the column
        assert _scalar(engine, "SELECT count(*) FROM transactions") == 1
        command.upgrade(cfg, rev)
        assert _column(engine) is not None
    finally:
        engine.dispose()
