"""
Phase 50 (D-03): which accounts a proposal touches, stamped at creation.

`scope.proposal_scope_ids(db, operation, payload)` on a write_world (synthetic rows, monai_test):
one row per operation, then the real tool end to end. [] means creator-only.
"""

import pytest
from sqlalchemy import text

from backend import scope, tools
from backend.db import SessionLocal, engine
from backend.tests.leak_fixture import write_world  # noqa: F401  (fixture)


@pytest.fixture()
def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def _add(*accounts):
    return {"rows": [{"before": None, "after": {"account": a}} for a in accounts]}


def _transfer(a, b):
    return {"rows": [{"before": None, "after": {"leg_a": {"account": a}, "leg_b": {"account": b}}}]}


def _ids(*tx_ids):
    return {"rows": [{"id": i} for i in tx_ids]}


def test_stamping_table(write_world, db):  # noqa: F811
    w = write_world
    shared, a_priv = w.accts["shared"], w.accts["A_priv"]
    ids = sorted([shared.id, a_priv.id])
    plain = next(t.id for t in w.txs if t.acct == "shared")
    cash, _ev, _ticker = w.extras.trade
    out_leg, in_leg = w.extras.pair_ids
    structural = ["add_account", "edit_account", "delete_account", "rename_category", "merge_category",
                  "add_holding", "edit_holding", "delete_holding", "add_funded_buy", "add_funded_sell",
                  "add_coupon", "no_such_operation"]

    with scope.as_user(w.uid["A"]):
        f = lambda op, payload: scope.proposal_scope_ids(db, op, payload)  # noqa: E731
        assert f("add_transaction", _add(shared.name)) == [shared.id]
        assert f("add_transaction", _add(shared.name, a_priv.name, shared.name)) == ids
        assert f("add_transaction", _add(shared.name, f"never {w.hex}")) == []
        assert f("add_transfer", _transfer(a_priv.name, shared.name)) == ids
        assert f("edit_transaction", _ids(plain)) == [shared.id]
        assert f("edit_transaction", _ids(cash)) == []
        assert f("delete_transaction", _ids(cash)) == []
        assert f("delete_transaction", _ids(out_leg)) == ids
        assert f("add_balance_adjustment", {"rows": [{"account_id": shared.id}]}) == [shared.id]
        for op in structural:
            assert f(op, _add(shared.name)) == [], op

    with scope.as_user(w.uid["C"]):  # the A_priv leg of the pair is invisible to C
        assert scope.proposal_scope_ids(db, "delete_transaction", _ids(in_leg)) == []
        assert scope.proposal_scope_ids(db, "delete_transaction", _ids(plain)) == [shared.id]
        assert scope.proposal_scope_ids(
            db, "add_balance_adjustment", {"rows": [{"account_id": a_priv.id}]}) == []


def test_real_tool_stamps_the_proposal(write_world):  # noqa: F811
    w = write_world
    with scope.as_user(w.uid["A"]):
        out = tools.propose_add_transaction("1995-11-20", -1000, w.accts["shared"].name)
    with engine.connect() as c:
        got = c.execute(text("SELECT scope_account_ids FROM proposals WHERE id = :i"),
                        {"i": out["proposal_id"]}).scalar_one()
    assert got == [w.accts["shared"].id]


def test_malformed_payload_is_creator_only(write_world, db):  # noqa: F811
    with scope.as_user(write_world.uid["A"]):
        assert scope.proposal_scope_ids(db, "add_transaction", {"rows": [{"after": {"amount": "1"}}]}) == []
        assert scope.proposal_scope_ids(db, "edit_transaction", {"rows": [{}]}) == []
