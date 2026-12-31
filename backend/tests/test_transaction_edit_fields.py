"""PUT /transactions/{id} applies date and account, and its audit row records only what was applied.

Synthetic rows from `write_world`: A owns A_priv, A_same and the shared account (members B and C);
extras.trade is the cash leg of B's funded buy, paid from the shared account.
"""

import datetime

import pytest
from sqlalchemy import text

from backend import scope
from backend.db import SessionLocal, engine
from backend.tests.leak_fixture import write_world  # noqa: F401  (fixture)
from backend.tests.test_leak_harness import _no_price_refresh  # noqa: F401  (autouse fixture)
from backend.tests.test_write_leak_harness import (
    TRADE_LOCK, assert_unchanged, counts, ghost, refused, row, same_answer, send, tx_id,
)


def put(authed, w, v, tid, **body):
    return send(authed, w, v, "PUT", f"/transactions/{tid}", json=body)


def last_audit(tid: int) -> dict:
    with engine.connect() as c:
        return c.execute(text("SELECT after FROM audit_log WHERE entity = 'transaction' AND entity_id = :i "
                              "AND operation = 'edit' ORDER BY id DESC LIMIT 1"), {"i": tid}).scalar_one()


def aware(d: datetime.datetime) -> str:
    """The stored naive date as the same instant in UTC, the way the browser sends it."""
    with engine.connect() as c:
        got = c.execute(text("SELECT CAST(CAST(:d AS timestamp) AS timestamptz)"), {"d": d}).scalar_one()
    return got.astimezone(datetime.timezone.utc).isoformat()


def test_edit_applies_date_like_create_does(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    when = "1996-02-03T20:15:30Z"
    made = send(authed, w, "A", "POST", "/transactions",
                json={"date": when, "amount": -1000, "account": w.accts["A_priv"].name})
    assert made.status_code == 201, made.text
    r = put(authed, w, "A", t, date=when)
    assert r.status_code == 200, r.text
    assert r.json()["date"] == made.json()["date"]
    assert last_audit(t) == {"date": r.json()["date"]}


def test_edit_moves_the_record_to_another_account(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    target = w.accts["shared"]
    r = put(authed, w, "A", t, account=target.name)
    assert r.status_code == 200, r.text
    assert r.json()["account_id"] == row("transactions", t)["account_id"] == target.id
    assert last_audit(t) == {"account": target.name, "account_id": target.id}


def test_only_the_owner_moves_records_out_of_a_shared_account(authed, write_world):
    w, t = write_world, tx_id(write_world, "shared")
    target = row("transactions", t)
    r = put(authed, w, "B", t, account=w.accts["B_priv"].name, notes="x")
    assert r.status_code in (403, 422) and "Only the account's owner can move" in r.text, r.text
    assert row("transactions", t) == target
    # A member still edits it in place.
    assert put(authed, w, "B", t, account=w.accts["shared"].name, notes="zz note").status_code == 200
    r = put(authed, w, "A", t, account=w.accts["A_priv"].name)
    assert r.status_code == 200, r.text
    assert row("transactions", t)["account_id"] == w.accts["A_priv"].id


def test_unknown_and_hidden_accounts_are_refused_alike(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    before, target = counts(), row("transactions", t)
    hidden, missing = w.accts["B_priv"].name, ghost(w)
    r1, r2 = put(authed, w, "A", t, account=hidden, notes="x"), put(authed, w, "A", t, account=missing, notes="x")
    assert r1.status_code == 422, r1.text
    same_answer(r1, hidden, r2, missing)
    assert_unchanged(before, counts())  # no account created, nothing audited
    assert row("transactions", t) == target


def test_account_in_another_currency_is_refused(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    usd = ghost(w, "usd")
    with engine.begin() as c:
        c.execute(text("INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', 'USD', :o)"),
                  {"n": usd, "o": w.uid["A"]})
    target = row("transactions", t)
    refused(put(authed, w, "A", t, account=usd), f"Account '{usd}' is in USD; this row is in IDR")
    assert row("transactions", t) == target


@pytest.mark.parametrize("field", ["date", "account"])
def test_trade_leg_keeps_its_date_and_account(authed, write_world, field):
    w = write_world
    cash = w.extras.trade[0]
    target = row("transactions", cash)
    new = {"date": "1996-02-03T10:00:00", "account": w.accts["B_priv"].name}[field]
    refused(put(authed, w, "B", cash, **{field: new}), TRADE_LOCK)
    assert row("transactions", cash) == target


def test_trade_leg_accepts_its_unchanged_date_and_account(authed, write_world):
    w = write_world
    cash = w.extras.trade[0]
    target = row("transactions", cash)
    r = put(authed, w, "B", cash, date=aware(target["date"]), account=w.accts["shared"].name, notes="zz note")
    assert r.status_code == 200, r.text
    after = row("transactions", cash)
    assert (after["date"], after["account_id"], after["notes"]) == (target["date"], target["account_id"], "zz note")
    assert last_audit(cash) == {"notes": "zz note"}


def test_notes_only_edit_leaves_the_date(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    exact = datetime.datetime(1995, 3, 10, 12, 34, 56, 789000)
    with engine.begin() as c:
        c.execute(text("UPDATE transactions SET date = :d WHERE id = :i"), {"d": exact, "i": t})
    assert put(authed, w, "A", t, notes="zz note").status_code == 200
    assert row("transactions", t)["date"] == exact


def test_edit_cannot_turn_a_record_into_a_transfer(authed, write_world):
    w, t = write_world, tx_id(write_world, "A_priv")
    assert put(authed, w, "A", t, is_transfer=True, notes="zz note").status_code == 200
    assert row("transactions", t)["is_transfer"] is False
    assert last_audit(t) == {"notes": "zz note"}


def test_stale_proposal_keeps_a_newer_date(authed, write_world):
    from backend import main, tools
    from backend.models import Proposal

    w, t = write_world, tx_id(write_world, "A_priv")
    with scope.as_user(w.uid["A"]):
        made = tools.propose_edit_transaction(t, notes="zz note")
    assert put(authed, w, "A", t, date="1996-02-03T10:00:00").status_code == 200
    moved = row("transactions", t)["date"]
    assert moved == datetime.datetime(1996, 2, 3, 10)
    with scope.as_user(w.uid["A"]), SessionLocal() as db:
        main._execute_proposal_payload(db, db.get(Proposal, made["proposal_id"]))
        db.commit()
    after = row("transactions", t)
    assert (after["date"], after["notes"]) == (moved, "zz note")
    assert "date" not in last_audit(t)


def test_reparenting_a_category_moves_the_kind_of_its_whole_subtree():
    from backend.models import Category
    from backend.writes import apply_edit_category

    with SessionLocal() as db:  # never committed
        def cat(name, kind, parent=None):
            c = Category(name=f"zz subtree {name}", kind=kind, color="#000000", parent_id=parent)
            db.add(c)
            db.flush()
            return c

        income, expense = cat("income", "income"), cat("expense", "expense")
        mid = cat("mid", "expense", expense.id)
        leaf = cat("leaf", "expense", mid.id)
        other = cat("other", "expense", expense.id)
        apply_edit_category(db, mid.id, {"parent_id": income.id}, None)
        db.flush()
        db.expire_all()
        assert [c.kind for c in (mid, leaf, other, expense)] == ["income", "income", "expense", "expense"]
        # Back to a root of its own, with a new kind.
        apply_edit_category(db, mid.id, {"parent_id": None, "kind": "expense"}, None)
        db.flush()
        db.expire_all()
        assert [c.kind for c in (mid, leaf)] == ["expense", "expense"]
