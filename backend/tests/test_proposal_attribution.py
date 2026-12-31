"""Phase 50 D-11: every record a proposal creates carries that proposal's id (transactions.proposal_id).

Each test approves one proposal through the approver route and reads the rows it created. A direct
POST /transactions leaves the column NULL. Synthetic values only; runs on monai_test and removes
what it creates.
"""
import uuid

import pytest
from sqlalchemy import text

from backend import scope
from backend.db import SessionLocal
from backend.tools import _make_proposal

P = "zz50pa-"
ACCTS = f"(SELECT id FROM accounts WHERE name LIKE '{P}%')"


@pytest.fixture(autouse=True)
def _signed_in(client, user_session):
    client.headers.update(user_session)
    yield
    client.headers.pop("X-Monai-Session", None)


def _purge(db) -> None:
    db.rollback()
    for sql in (
        f"DELETE FROM audit_log WHERE entity = 'transaction' AND entity_id IN (SELECT id FROM transactions WHERE account_id IN {ACCTS})",
        f"DELETE FROM portfolio_events WHERE platform_id IN (SELECT id FROM platforms WHERE name LIKE '{P}%')",
        f"DELETE FROM holdings WHERE platform_id IN (SELECT id FROM platforms WHERE name LIKE '{P}%')",
        f"DELETE FROM transactions WHERE account_id IN {ACCTS}",
        f"DELETE FROM audit_log WHERE entity IN ('account', 'holding') AND (after->>'name' LIKE '{P}%' OR after->>'ticker' LIKE 'ZZ50PA%')",
        f"DELETE FROM accounts WHERE name LIKE '{P}%'",
        f"DELETE FROM platforms WHERE name LIKE '{P}%'",
        f"DELETE FROM proposals WHERE payload::text LIKE '%{P}%' OR payload::text LIKE '%ZZ50PA%'",
    ):
        db.execute(text(sql))
    db.commit()


@pytest.fixture()
def db():
    s = SessionLocal()
    _purge(s)
    try:
        yield s
    finally:
        _purge(s)
        s.close()


def _account(db) -> str:
    from backend.models import Account

    name = f"{P}{uuid.uuid4().hex[:6]}"
    db.add(Account(name=name, type="liquid", currency="IDR"))
    db.commit()
    return name


def _approve(client, approver_key, op, rows) -> str:
    pid, _ = _make_proposal(op, {"operation": op, "rows": rows})
    r = client.post(f"/proposals/{pid}/approve", headers={"MONAI_APPROVER_KEY": approver_key})
    assert r.status_code == 200, r.text
    return pid


def _stamped(db, pid) -> list[str]:
    """Names of the accounts holding a record stamped with `pid`, one entry per record."""
    return sorted(db.execute(text(
        "SELECT a.name FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.proposal_id = :p"
    ), {"p": pid}).scalars())


def test_add_transaction_is_stamped(client, approver_key, db):
    acc = _account(db)
    pid = _approve(client, approver_key, "add_transaction", [
        {"before": None, "after": {"account": acc, "amount": "-1000", "date": "1995-03-01", "merchant": "zz50pa m"}}])
    assert _stamped(db, pid) == [acc]


def test_transfer_stamps_both_legs(client, approver_key, db):
    a, b = _account(db), _account(db)
    leg = lambda acc, amt: {"account": acc, "amount": amt, "currency": "IDR", "date": "1995-03-02"}
    pid = _approve(client, approver_key, "add_transfer", [
        {"before": None, "after": {"leg_a": leg(a, "-2000"), "leg_b": leg(b, "2000")}}])
    assert _stamped(db, pid) == sorted([a, b])


def _platform_and_holding(db, ticker, qty):
    from backend.models import Platform
    from backend.writes import apply_add_holding

    plat = Platform(name=f"{P}{uuid.uuid4().hex[:6]}", kind="exchange")
    db.add(plat)
    db.flush()
    if qty:
        apply_add_holding(db, {"ticker": ticker, "quantity": qty, "avg_cost": 1, "platform_id": plat.id})
    db.commit()
    return plat.id


def test_funded_buy_stamps_the_cash_leg(client, approver_key, db):
    acc, plat = _account(db), _platform_and_holding(db, "ZZ50PAB", 0)
    pid = _approve(client, approver_key, "add_funded_buy", [{"before": None, "after": {
        "source_account_name": acc, "platform_id": plat, "ticker": "ZZ50PAB",
        "quantity": 10, "price": 100, "cash_amount": 1000, "date": "1995-03-03"}}])
    assert _stamped(db, pid) == [acc]


def test_coupon_stamps_the_cash_leg(client, approver_key, db):
    from backend.models import Account

    acc = _account(db)
    acc_id = db.query(Account.id).filter(Account.name == acc).scalar()
    plat = _platform_and_holding(db, "ZZ50PAC", 1000)
    pid = _approve(client, approver_key, "add_coupon", [{"before": None, "after": {
        "ticker": "ZZ50PAC", "platform_id": plat, "account_id": acc_id, "amount": "500", "date": "1995-03-04"}}])
    assert _stamped(db, pid) == [acc]


def test_balance_adjustment_is_stamped(client, approver_key, db):
    from backend.models import Account

    acc = _account(db)
    acc_id = db.query(Account.id).filter(Account.name == acc).scalar()
    pid = _approve(client, approver_key, "add_balance_adjustment", [{"account_id": acc_id, "target_balance": "5000"}])
    assert _stamped(db, pid) == [acc]


def test_direct_post_leaves_null(authed, db):
    client = authed
    acc = _account(db)
    r = client.post("/transactions", json={"account": acc, "amount": "-100", "date": "1995-03-05T00:00:00"})
    assert r.status_code in (200, 201), r.text
    assert db.execute(text(
        f"SELECT count(*) FROM transactions WHERE account_id IN {ACCTS} AND proposal_id IS NOT NULL")).scalar() == 0


def test_context_resets_after_success_and_after_refusal(db):
    from fastapi import HTTPException

    from backend.main import _execute_and_commit
    from backend.models import Proposal

    acc = _account(db)
    ok_id, _ = _make_proposal("add_transaction", {"operation": "add_transaction", "rows": [
        {"before": None, "after": {"account": acc, "amount": "-100", "date": "1995-03-06"}}]})
    _execute_and_commit(db, db.get(Proposal, uuid.UUID(ok_id)))
    assert scope.CURRENT_PROPOSAL_ID.get() is None

    bad_id, _ = _make_proposal("add_transaction", {"operation": "add_transaction", "rows": [
        {"before": None, "after": {"account": acc, "amount": "-100", "currency": "USD", "date": "1995-03-06"}}]})
    with pytest.raises(HTTPException) as e:
        _execute_and_commit(db, db.get(Proposal, uuid.UUID(bad_id)))
    assert e.value.status_code == 422
    assert scope.CURRENT_PROPOSAL_ID.get() is None
