"""Tests for migration 028 (transactions.proposal_id: additive, nullable, no foreign key).

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic.
"""
import pytest
from sqlalchemy import create_engine, text

from backend.tests.migration_helpers import _cfg, _column, _rev_after, _scalar, default_admin, scratch_url

pytestmark = pytest.mark.usefixtures("default_admin")
PRE_028 = "0ad20b703fe9"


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
        assert _column(engine, "transactions", "proposal_id") is None
        with engine.begin() as c:
            u = c.execute(text("INSERT INTO users (username) VALUES ('zz50mig') RETURNING id")).scalar_one()
            a = c.execute(text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                               "VALUES ('zz50 liquid', 'liquid', 'IDR', :o) RETURNING id"), {"o": u}).scalar_one()
            c.execute(text("INSERT INTO transactions (date, amount, currency, account_id, is_transfer) "
                           "VALUES ('1995-01-01', 100, 'IDR', :a, false)"), {"a": a})
        rev = _rev_after(cfg, PRE_028)
        command.upgrade(cfg, rev)
        assert _column(engine, "transactions", "proposal_id") == ("uuid", "YES")
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE proposal_id IS NULL") == 1
        assert _views_carry_column(engine) == (True, True)
        assert _scalar(engine, "SELECT count(*) FROM information_schema.table_constraints tc "
                               "JOIN information_schema.key_column_usage k USING (constraint_name, table_name) "
                               "WHERE tc.table_name = 'transactions' AND k.column_name = 'proposal_id'") == 0
        command.downgrade(cfg, PRE_028)
        assert _column(engine, "transactions", "proposal_id") is None
        assert _views_carry_column(engine) == (False, False)  # the views come back, without the column
        assert _scalar(engine, "SELECT count(*) FROM transactions") == 1
        command.upgrade(cfg, rev)
        assert _column(engine, "transactions", "proposal_id") is not None
    finally:
        engine.dispose()
