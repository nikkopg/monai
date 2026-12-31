"""Phase 49 sharing behaviour (SHARE-01, 03, 04, 06, 07): share, unshare, leave, preview, directory.

Synthetic zz48/zz49 names only, from `write_world` (a fresh four-user world per test: A owns the
shared account, B and C are its members, D sees nothing). Expected figures are derived from the
rows read back in the test, never typed. SHARING_CASE_IDS names the tests that prove each
classified route; test_leak_harness.test_every_route_is_classified reads it.
"""

import datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from backend import fx
from backend.db import engine
from backend.tests.leak_fixture import has_number, write_world  # noqa: F401  (fixture)
from backend.tests.test_leak_harness import (  # noqa: F401  (_no_price_refresh is an autouse fixture)
    MISSING_INT, _no_price_refresh, _parity, call_tool, win,
)
from backend.tests.test_write_leak_harness import assert_unchanged, counts, refused, send

OWNER_ONLY = "Only the account's owner can change who it's shared with"
NOT_LIQUID = "Only a bank or cash account can be shared"
SHARE_RACE = "That person already has access, or this account can't be shared"
SAME_NAME = "Two accounts would end up with the same name. Rename one of them first"


def username(w, v: str) -> str:
    with engine.connect() as c:
        return c.execute(text("SELECT username FROM users WHERE id = :i"), {"i": w.uid[v]}).scalar_one()


def share(authed, w, v: str, account_id: int, target):
    """POST a member as viewer v; `target` is a viewer key or a raw user id."""
    uid = w.uid[target] if isinstance(target, str) else target
    return send(authed, w, v, "POST", f"/accounts/{account_id}/members", json={"user_id": uid})


def audit_rows(account_id: int, operation: str | None = None) -> list:
    sql = "SELECT operation, after FROM audit_log WHERE entity = 'account_member' AND entity_id = :a"
    if operation:
        sql += " AND operation = :o"
    with engine.connect() as c:
        return [dict(r) for r in c.execute(text(sql), {"a": account_id, "o": operation}).mappings()]


def member_ids(account_id: int) -> set:
    with engine.connect() as c:
        return set(c.execute(text("SELECT user_id FROM account_members WHERE account_id = :a"),
                             {"a": account_id}).scalars())


def test_share_then_member_sees_it(authed, write_world):
    w = write_world
    acct = w.accts["A_priv"]
    r = share(authed, w, "A", acct.id, "D")
    assert r.status_code == 201, r.text
    assert member_ids(acct.id) == {w.uid["D"]}

    seen = send(authed, w, "D", "GET", "/accounts")
    assert acct.id in [a["id"] for a in seen.json()]
    rows = send(authed, w, "D", "GET", "/transactions", params={"account_id": acct.id, "limit": 500})
    expected = [t.id for t in w.txs if t.acct == "A_priv"] + [w.extras.pair_ids[0]]  # the pair's out leg
    assert sorted(t["id"] for t in rows.json()) == sorted(expected)

    (audit,) = audit_rows(acct.id)
    assert audit["operation"] == "add"
    assert audit["after"] == {"account_id": acct.id, "account_name": acct.name,
                              "user_id": w.uid["D"], "username": username(w, "D")}


def test_share_owner_only(authed, write_world):
    w = write_world
    before = counts()
    refused(share(authed, w, "B", w.accts["shared"].id, "D"), OWNER_ONLY)
    hidden = share(authed, w, "B", w.accts["A_priv"].id, "D")
    missing = share(authed, w, "B", MISSING_INT, "D")
    _parity(hidden, w.accts["A_priv"].id, missing, MISSING_INT)
    assert_unchanged(before, counts())


def test_share_refusals(authed, write_world):
    w = write_world
    with engine.begin() as c:
        invest = c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                 "VALUES (:n, 'investment', 'IDR', :o) RETURNING id"),
            {"n": f"zz49 invest {w.hex}", "o": w.uid["A"]}).scalar_one()
    priv = w.accts["A_priv"].id
    before = counts()

    refused(share(authed, w, "A", invest, "D"), NOT_LIQUID)
    refused(share(authed, w, "A", priv, "A"), "You already own this account")
    refused(share(authed, w, "A", priv, MISSING_INT), "That person can't be found")
    refused(share(authed, w, "A", w.accts["shared"].id, "C"), f"{username(w, 'C')} already has access")
    collide = share(authed, w, "A", w.accts["A_same"].id, "B")
    refused(collide, SAME_NAME)
    assert username(w, "A") not in collide.text and username(w, "B") not in collide.text
    assert_unchanged(before, counts())

    with engine.begin() as c:
        c.execute(text("UPDATE users SET is_active = false WHERE id = :i"), {"i": w.uid["D"]})
    refused(share(authed, w, "A", priv, "D"), "That person can't be found")
    assert_unchanged(before, counts())


def test_share_twice(authed, write_world):
    w = write_world
    acct = w.accts["A_priv"].id
    assert share(authed, w, "A", acct, "D").status_code == 201
    refused(share(authed, w, "A", acct, "D"), f"{username(w, 'D')} already has access")
    assert member_ids(acct) == {w.uid["D"]}
    assert len(audit_rows(acct)) == 1


def leave(authed, w, v: str, account_id: int, target: str | None = None):
    uid = w.uid[target or v]
    return send(authed, w, v, "DELETE", f"/accounts/{account_id}/members/{uid}")


def funded_events(w, v: str, account_id: int) -> list:
    """Ids of v's portfolio events whose cash leg sits in the account (the trades WR-03 locks)."""
    with engine.connect() as c:
        return sorted(c.execute(
            text("SELECT e.id FROM portfolio_events e JOIN platforms p ON p.id = e.platform_id "
                 "JOIN transactions t ON t.id = e.transaction_id "
                 "WHERE p.owner_user_id = :u AND t.account_id = :a"),
            {"u": w.uid[v], "a": account_id}).scalars())


def drop_funded(authed, w, v: str, account_id: int) -> None:
    """Delete v's funded trades through the API, as a member must before leaving (WR-03)."""
    for event_id in funded_events(w, v, account_id):
        r = send(authed, w, v, "DELETE", f"/portfolio-events/{event_id}")
        assert r.status_code == 200, r.text


def sees(authed, w, v: str, account_id: int) -> bool:
    return account_id in [a["id"] for a in send(authed, w, v, "GET", "/accounts").json()]


def test_unshare_and_leave(authed, write_world):
    w = write_world
    shared = w.accts["shared"].id
    before = counts()
    refused(leave(authed, w, "B", shared, "C"), OWNER_ONLY)
    assert_unchanged(before, counts())
    hidden = leave(authed, w, "D", shared, "C")
    missing = leave(authed, w, "D", MISSING_INT, "C")
    _parity(hidden, shared, missing, MISSING_INT)
    refused(leave(authed, w, "A", shared, "D"), f"{username(w, 'D')} doesn't have access")
    assert audit_rows(shared) == []

    r = leave(authed, w, "A", shared, "C")
    assert r.status_code == 200, r.text
    assert [m["username"] for m in r.json()["members"]] == [username(w, "B")]
    assert not sees(authed, w, "C", shared)
    (row,) = audit_rows(shared, "delete")
    assert row["after"] == {"account_id": shared, "account_name": w.accts["shared"].name,
                            "user_id": w.uid["C"], "username": username(w, "C")}

    drop_funded(authed, w, "B", shared)
    r = leave(authed, w, "B", shared)
    assert r.status_code == 200 and r.json() == {"status": "left"}
    assert not sees(authed, w, "B", shared)
    assert member_ids(shared) == set()
    assert {r["after"]["user_id"] for r in audit_rows(shared, "delete")} == {w.uid["B"], w.uid["C"]}

    again = leave(authed, w, "B", shared)
    _parity(again, shared, leave(authed, w, "B", MISSING_INT), MISSING_INT)


def _shared_rows(shared: int) -> list:
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(
            text("SELECT id, account_id, amount, created_by_user_id FROM transactions WHERE account_id = :a "
                 "ORDER BY id"), {"a": shared})]


def test_leave_keeps_records(authed, write_world):
    """B's other records stay in the shared account after B leaves. B's funded trade does not:
    WR-03 makes B delete it first, and that takes its cash leg with it."""
    w = write_world
    shared = w.accts["shared"].id
    cash = w.extras.trade[0]
    rows_before = _shared_rows(shared)
    assert {r[0] for r in rows_before if r[3] == w.uid["B"]} >= {cash, w.extras.adjustment_id}

    drop_funded(authed, w, "B", shared)
    rows_after_drop = _shared_rows(shared)
    assert {r[0] for r in rows_before} - {r[0] for r in rows_after_drop} == {cash}

    assert leave(authed, w, "B", shared).status_code == 200
    assert _shared_rows(shared) == rows_after_drop
    kept = {r[0] for r in _shared_rows(shared)}
    assert w.extras.adjustment_id in kept and w.extras.pair_ids[1] in kept


def _second_trade(w, shared: int) -> None:
    """A second funded buy for B from the shared account, copied from the seeded one."""
    cash, event, _ = w.extras.trade
    with engine.begin() as c:
        tx = c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
                 "created_by_user_id) SELECT date, amount, currency, category, merchant || ' 2', account_id, "
                 "is_transfer, created_by_user_id FROM transactions WHERE id = :i RETURNING id"), {"i": cash}).scalar_one()
        c.execute(
            text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, currency, "
                 "transaction_id, source_account_id) SELECT date, ticker, event_type, quantity, price, platform_id, "
                 "currency, :tx, source_account_id FROM portfolio_events WHERE id = :e"), {"tx": tx, "e": event})


def test_trade_lock(authed, write_world):
    """WR-03: a member whose investment trades were paid from the account cannot leave, and the
    owner cannot remove them, until those trades are deleted."""
    w = write_world
    shared = w.accts["shared"].id
    b = username(w, "B")
    _second_trade(w, shared)
    ids = funded_events(w, "B", shared)
    n = len(ids)
    assert n == 2
    before = counts()

    refused(leave(authed, w, "B", shared), f"{n} of your investment trades were paid from this account. Delete them first")
    refused(leave(authed, w, "A", shared, "B"),
            f"{b} has investment trades that were paid from this account. Ask {b} to delete them first")
    assert_unchanged(before, counts())
    assert w.uid["B"] in member_ids(shared)

    assert send(authed, w, "B", "DELETE", f"/portfolio-events/{ids[0]}").status_code == 200
    assert len(funded_events(w, "B", shared)) == 1
    before = counts()
    refused(leave(authed, w, "B", shared), "One of your investment trades was paid from this account. Delete it first")
    assert_unchanged(before, counts())
    assert w.uid["B"] in member_ids(shared)

    drop_funded(authed, w, "B", shared)
    assert leave(authed, w, "B", shared).status_code == 200
    assert w.uid["B"] not in member_ids(shared)


def test_coupon_guard(authed, write_world):
    w = write_world
    shared = w.accts["shared"].id
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id, "
                 "coupon_rate, coupon_day, coupon_account_id) "
                 "VALUES (:t, 1, 1000000, 'IDR', 'bond', :p, 6.5, 15, :a)"),
            {"t": f"ZZ49BOND{w.hex.upper()}", "p": w.platform_id["B"], "a": shared})
    before = counts()
    b = username(w, "B")
    refused(leave(authed, w, "B", shared),
            "One of your holdings pays its coupon into this account. Change the coupon account first")
    refused(leave(authed, w, "A", shared, "B"),
            f"{b} still pays a bond coupon into this account. Ask {b} to change the coupon account first")
    assert_unchanged(before, counts())
    assert w.uid["B"] in member_ids(shared)


def test_members_list(authed, write_world):
    w = write_world
    shared = w.accts["shared"].id
    want = {"owner": {"id": w.uid["A"], "username": username(w, "A"), "is_active": True},
            "members": [{"id": w.uid[v], "username": username(w, v), "is_active": True} for v in ("B", "C")]}
    for v in ("A", "B", "C"):
        r = send(authed, w, v, "GET", f"/accounts/{shared}/members")
        assert r.status_code == 200 and r.json() == want, f"viewer {v}: {r.text}"
    hidden = send(authed, w, "D", "GET", f"/accounts/{shared}/members")
    missing = send(authed, w, "D", "GET", f"/accounts/{MISSING_INT}/members")
    _parity(hidden, shared, missing, MISSING_INT)


def _new_account(w, owner: str, label: str, currency: str = "IDR", amounts=()) -> int:
    with engine.begin() as c:
        acc = c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                 "VALUES (:n, 'liquid', :c, :o) RETURNING id"),
            {"n": f"zz49 {label} {w.hex}", "c": currency, "o": w.uid[owner]}).scalar_one()
        for i, amount in enumerate(amounts):
            c.execute(
                text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, "
                     "is_transfer, category_id, created_by_user_id) "
                     "VALUES (:d, :a, :c, :cat, :m, :acc, false, :cid, :cb)"),
                {"d": datetime.datetime(1995, 10, 1 + i, 12), "a": amount, "c": currency, "cat": w.category,
                 "m": f"zz49 {label} {i} {w.hex}", "acc": acc, "cid": w.category_id, "cb": w.uid[owner]})
    return acc


def preview(authed, w, v: str, account_id: int, target, action: str):
    uid = w.uid[target] if isinstance(target, str) else target
    return send(authed, w, v, "GET", f"/accounts/{account_id}/members/preview",
                params={"user_id": uid, "action": action})


def _sum_and_count(account_id: int) -> tuple:
    with engine.connect() as c:
        return tuple(c.execute(
            text("SELECT COALESCE(SUM(amount), 0), COUNT(*) FROM transactions WHERE account_id = :a"),
            {"a": account_id}).one())


def test_preview(authed, write_world):
    w = write_world
    acct = w.accts["A_priv"].id
    own = _new_account(w, "D", "d own", amounts=(987_000, -12_000))
    total, n = _sum_and_count(acct)

    add = preview(authed, w, "A", acct, "D", "add")
    assert add.status_code == 200, add.text
    body = add.json()
    assert Decimal(str(body["balance"])) == total and body["record_count"] == n
    assert body["account_id"] == acct and body["currency"] == "IDR"
    assert Decimal(str(body["balance_idr"])) == total
    assert Decimal(str(body["net_worth_change_idr"])) == total
    rem = preview(authed, w, "A", acct, "D", "remove").json()
    assert Decimal(str(rem["net_worth_change_idr"])) == -total and rem["balance"] == body["balance"]

    # Nothing about D's own account reaches A.
    with engine.connect() as c:
        own_name = c.execute(text("SELECT name FROM accounts WHERE id = :i"), {"i": own}).scalar_one()
    assert own_name not in add.text
    assert not has_number(add.text, "987000") and not has_number(add.text, "975000")

    # The IDR figure is what the member's account_balances shows once shared.
    assert share(authed, w, "A", acct, "D").status_code == 201
    shown = next(r for r in call_tool(w, "D", "account_balances")["rows"] if r["id"] == acct)
    assert Decimal(str(shown["current_balance"])) == Decimal(str(body["balance_idr"]))

    refused(preview(authed, w, "B", w.accts["shared"].id, "D", "add"), OWNER_ONLY)
    hidden = preview(authed, w, "D", w.accts["A_same"].id, "D", "add")
    missing = preview(authed, w, "D", MISSING_INT, "D", "add")
    _parity(hidden, w.accts["A_same"].id, missing, MISSING_INT)


def test_preview_zero_and_negative(authed, write_world):
    w = write_world
    empty = _new_account(w, "A", "empty")
    debt = _new_account(w, "A", "debt", amounts=(-123_000,))
    z = preview(authed, w, "A", empty, "D", "add").json()
    assert z["record_count"] == 0 and Decimal(str(z["net_worth_change_idr"])) == 0
    total, _ = _sum_and_count(debt)
    assert total < 0
    assert Decimal(str(preview(authed, w, "A", debt, "D", "add").json()["net_worth_change_idr"])) == total
    assert Decimal(str(preview(authed, w, "A", debt, "D", "remove").json()["net_worth_change_idr"])) == -total


def test_preview_usd_rate(authed, write_world, monkeypatch):
    w = write_world
    usd = _new_account(w, "A", "usd", currency="USD", amounts=(500,))
    total, _ = _sum_and_count(usd)
    rate = Decimal("16000")
    monkeypatch.setattr(fx, "spot_stale_ok", lambda cur, db: (rate, datetime.date.today(), False))
    body = preview(authed, w, "A", usd, "D", "add").json()
    assert body["currency"] == "USD" and Decimal(str(body["balance"])) == total
    assert Decimal(str(body["balance_idr"])) == fx.at_rate(total, rate)
    assert Decimal(str(body["net_worth_change_idr"])) == fx.at_rate(total, rate)

    def no_rate(cur, db):
        raise fx.FxUnavailable("no rate")

    monkeypatch.setattr(fx, "spot_stale_ok", no_rate)
    body = preview(authed, w, "A", usd, "D", "remove").json()
    assert body["balance_idr"] is None and body["net_worth_change_idr"] is None
    assert Decimal(str(body["balance"])) == total


def test_directory(authed, write_world):
    w = write_world
    rows = send(authed, w, "A", "GET", "/users/directory").json()
    assert all(set(r) == {"id", "username"} for r in rows)
    ids = [r["id"] for r in rows]
    assert w.uid["A"] not in ids
    assert all(w.uid[v] in ids for v in ("B", "C", "D"))
    assert ids.index(w.uid["B"]) < ids.index(w.uid["C"]) < ids.index(w.uid["D"])
    with engine.begin() as c:
        c.execute(text("UPDATE users SET is_active = false WHERE id = :i"), {"i": w.uid["D"]})
    assert w.uid["D"] not in [r["id"] for r in send(authed, w, "A", "GET", "/users/directory").json()]



def test_accounts_shared_with(authed, write_world):
    w = write_world
    shared, priv = w.accts["shared"].id, w.accts["A_priv"].id
    members = sorted([username(w, "B"), username(w, "C")])

    def rows(v):
        return {a["id"]: a for a in send(authed, w, v, "GET", "/accounts").json()}

    a = rows("A")
    assert (a[shared]["is_owner"], a[shared]["owner_username"], a[shared]["member_usernames"]) == (
        True, username(w, "A"), members)
    assert (a[priv]["is_owner"], a[priv]["owner_username"], a[priv]["member_usernames"]) == (
        True, username(w, "A"), [])
    for v in ("B", "C"):
        row = rows(v)[shared]
        assert (row["is_owner"], row["owner_username"], row["member_usernames"]) == (
            False, username(w, "A"), members)
    made = send(authed, w, "A", "POST", "/accounts", json={"name": f"zz49 fresh {w.hex}", "type": "liquid"})
    assert made.status_code == 201
    assert (made.json()["is_owner"], made.json()["member_usernames"]) == (True, [])


def records(authed, w, v: str, **params) -> list:
    r = send(authed, w, v, "GET", "/transactions", params={"limit": 500, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_records_created_by(authed, write_world):
    w = write_world
    shared = w.accts["shared"].id
    orphan_merchant = f"zz49 orphan {w.hex}"
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
                 "category_id, created_by_user_id) VALUES (:d, -1000, 'IDR', :c, :m, :a, false, :cid, NULL)"),
            {"d": datetime.datetime(1995, 10, 1, 12), "c": w.category, "m": orphan_merchant,
             "a": w.accts["A_priv"].id, "cid": w.category_id})
    for v in ("A", "B", "C"):
        by_id = {t["id"]: t for t in records(authed, w, v, account_id=shared)}
        assert by_id[w.extras.adjustment_id]["created_by"] == username(w, "B"), f"viewer {v}: adjustment author"
        plain = [by_id[t.id] for t in w.txs if t.acct == "shared"]
        assert plain and {t["created_by"] for t in plain} == {username(w, "A")}, f"viewer {v}: plain records"
    mine = {t["merchant"]: t for t in records(authed, w, "A")}
    assert mine[orphan_merchant]["created_by"] is None

def _leg(w, amount: int, merchant: str, event_type: str) -> tuple:
    """A cash leg on the shared account plus B's linked portfolio event; returns (tx id, event id)."""
    ticker = w.event["B"][2]
    with engine.begin() as c:
        tx = c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
                 "category_id, created_by_user_id) VALUES (:d, :a, 'IDR', :c, :m, :acc, false, :cid, :cb) RETURNING id"),
            {"d": datetime.datetime(1995, 11, 1, 12), "a": amount, "c": w.category, "m": merchant,
             "acc": w.accts["shared"].id, "cid": w.category_id, "cb": w.uid["B"]}).scalar_one()
        ev = c.execute(
            text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, currency, "
                 "transaction_id, source_account_id) VALUES ('1995-11-01', :t, :e, 1, :p, :pl, 'IDR', :tx, :src) "
                 "RETURNING id"),
            {"t": ticker, "e": event_type, "p": abs(amount), "pl": w.platform_id["B"], "tx": tx,
             "src": w.accts["shared"].id}).scalar_one()
    return tx, ev


def test_trade_leg_fields(authed, write_world):
    w = write_world
    shared = w.accts["shared"].id
    cash = w.extras.trade[0]
    sell, _ = _leg(w, 123_000, f"zz49 sale {w.hex}", "sell")
    plain = next(t.id for t in w.txs if t.acct == "shared")
    want = {cash: ("buy", "B"), sell: ("sell", "B"), plain: (None, None)}
    for v in ("A", "B", "C"):
        by_id = {t["id"]: t for t in records(authed, w, v, account_id=shared)}
        for tid, (kind, owner) in want.items():
            row = by_id[tid]
            assert row["trade_kind"] == kind, f"viewer {v}, tx {tid}"
            assert row["trade_locked"] is (owner is not None and v != owner), f"viewer {v}, tx {tid}"


def test_coupon_mask(authed, write_world):
    w = write_world
    ticker = w.event["B"][2]
    legacy = f"Coupon {ticker}"
    coupon, _ = _leg(w, 456_000, legacy, "dividend")
    for v in ("A", "B", "C"):
        row = next(t for t in records(authed, w, v, account_id=w.accts["shared"].id) if t["id"] == coupon)
        assert row["trade_kind"] == "coupon"
        assert row["merchant"] == (legacy if v == "B" else "Investment income"), f"viewer {v}"
    for v in ("A", "C"):
        body = send(authed, w, v, "GET", "/transactions", params={"limit": 500}).text
        leaked = [t for t in (*w.private_tickers("B"), ticker, w.platform_name["B"], legacy) if t in body]
        assert not leaked, f"viewer {v} reads B's trade details: {leaked}"


def test_counter_leg_hidden(authed, write_world):
    w = write_world
    mine, theirs = w.extras.pair_ids  # A's private leg, the leg on the shared account
    for v, hidden in (("A", False), ("B", True), ("C", True)):
        by_id = {t["id"]: t for t in records(authed, w, v)}
        assert by_id[theirs]["counter_leg_hidden"] is hidden, f"viewer {v}"
        assert all(not t["counter_leg_hidden"] for t in by_id.values() if t["id"] != theirs), f"viewer {v}"
        if v != "A":
            assert mine not in by_id and w.accts["A_priv"].name not in str(by_id)
    assert records(authed, w, "A", account_id=w.accts["A_priv"].id)[0]["counter_leg_hidden"] is False

def _balance(account_id: int) -> Decimal:
    return Decimal(str(_sum_and_count(account_id)[0]))


def _net_worth(authed, w, v: str) -> dict:
    r = send(authed, w, v, "GET", "/net-worth")
    assert r.status_code == 200, r.text
    return r.json()


def _trend(authed, w, v: str) -> dict:
    r = send(authed, w, v, "GET", "/cashflow/networth-history", params={"months": 72})
    assert r.status_code == 200, r.text
    return r.json()


def _ended_on(account_id: int, user_id: int) -> datetime.date:
    with engine.connect() as c:
        return c.execute(
            text("SELECT max(created_at) FROM audit_log WHERE entity = 'account_member' AND operation = 'delete' "
                 "AND entity_id = :a AND after->>'user_id' = CAST(:u AS text)"),
            {"a": account_id, "u": user_id}).scalar_one().date()


def _note(name: str, d: datetime.date) -> str:
    return f"{name} is no longer shared with you (since {d.day} {d:%b %Y}), so it's left out of every month."


def test_counted_once(authed, write_world):
    w = write_world
    shared = w.accts["shared"]
    total = _balance(shared.id)
    clash = w.accts["B_clash"].id
    # The empty account is shared with C too: it lists once and adds nothing.
    empty = _new_account(w, "A", "empty")
    assert share(authed, w, "A", empty, "C").status_code == 201
    for v in ("A", "B", "C"):
        nw = _net_worth(authed, w, v)
        mine = [r for r in nw["liquid_accounts"] if r["id"] == shared.id]
        assert len(mine) == 1 and Decimal(str(mine[0]["current_balance"])) == total, f"viewer {v}: net worth row"
        assert Decimal(str(nw["liquid_total"])) == sum((_balance(i) for i in w.visible_account_ids(v)), Decimal(0)), (
            f"viewer {v}: liquid total")
        assert [r["id"] for r in nw["liquid_accounts"]].count(empty) == (v != "B"), f"viewer {v}: empty account"
        summary = send(authed, w, v, "GET", "/cashflow/summary", params=win(w)).json()["accounts"]
        row = [r for r in summary if r["id"] == shared.id]
        assert len(row) == 1 and Decimal(str(row[0]["current_balance"])) == total, f"viewer {v}: summary row"
        key = shared.name if v != "B" or shared.id < clash else f"{shared.name} ({shared.id})"
        latest = _trend(authed, w, v)["rows"][-1]["liquid"]["by_account"]
        assert Decimal(str(latest[key])) == total, f"viewer {v}: latest trend month"
    c_alone = _net_worth(authed, w, "C")
    assert Decimal(str(c_alone["liquid_total"])) == total  # the empty account adds nothing


def test_trend_note(authed, write_world):
    w = write_world
    shared = w.accts["shared"]
    total = _balance(shared.id)
    assert _trend(authed, w, "C")["notes"] == []
    before = Decimal(str(_net_worth(authed, w, "C")["total"]))
    assert leave(authed, w, "A", shared.id, "C").status_code == 200

    body = _trend(authed, w, "C")
    assert body["notes"] == [_note(shared.name, _ended_on(shared.id, w.uid["C"]))]
    assert all(not r["liquid"]["by_account"] for r in body["rows"]), "no month includes the account"
    assert before - Decimal(str(_net_worth(authed, w, "C")["total"])) == total
    assert _trend(authed, w, "B")["notes"] == [] and _trend(authed, w, "A")["notes"] == []

    assert share(authed, w, "A", shared.id, "C").status_code == 201
    assert _trend(authed, w, "C")["notes"] == []


def test_trend_note_order(authed, write_world):
    w = write_world
    first = _new_account(w, "A", "first", amounts=(100_000,))
    second = _new_account(w, "A", "second", amounts=(200_000,))
    names = {}
    with engine.connect() as c:
        for i in (first, second):
            names[i] = c.execute(text("SELECT name FROM accounts WHERE id = :i"), {"i": i}).scalar_one()
    for i in (first, second):
        assert share(authed, w, "A", i, "D").status_code == 201
    assert leave(authed, w, "A", first, "D").status_code == 200
    assert leave(authed, w, "A", second, "D").status_code == 200
    day = _ended_on(first, w.uid["D"])
    assert _trend(authed, w, "D")["notes"] == [_note(names[second], day), _note(names[first], day)]

    assert share(authed, w, "A", first, "D").status_code == 201
    assert leave(authed, w, "A", first, "D").status_code == 200
    assert _trend(authed, w, "D")["notes"] == [_note(names[first], day), _note(names[second], day)]


def test_admin_trend_has_no_notes(authed):
    r = authed.get("/cashflow/networth-history", params={"months": 12})
    assert r.status_code == 200 and r.json()["notes"] == []


def test_auto_create_refuses_a_case_only_name_clash(authed, write_world):
    """WR-01 (D-11): an auto-created account must not repeat a visible name in another case."""
    from backend.tests.test_write_leak_harness import _import

    w = write_world
    shared, a_priv = w.accts["shared"].name, w.accts["A_priv"].name
    before = counts()
    tx = {"date": "1995-05-05T12:00:00", "amount": "-1000", "account": shared.upper(), "merchant": f"zz49 {w.hex}"}
    assert send(authed, w, "C", "POST", "/transactions", json=tx).status_code == 422
    assert _import(authed, w, "A", a_priv.upper()).status_code == 422
    head = "account;category;currency;amount;type;note;date;transfer"
    body = "".join(f"{n};{w.category};IDR;-1000;Expenses;zz49 import {w.hex};1995-05-05;false\n"
                   for n in (f"zz49 new {w.hex}", f"ZZ49 NEW {w.hex}"))
    r = send(authed, w, "C", "POST", "/import", files={"file": ("zz49.csv", f"{head}\n{body}".encode(), "text/csv")})
    assert r.status_code == 422, r.text[:160]
    assert_unchanged(before, counts())


def test_confirmed_delete_of_a_hidden_row_refuses(write_world):
    """WR-02: the confirm path's delete of a hidden or missing row is refused, with no audit row."""
    from backend import scope
    from backend.db import SessionLocal
    from backend.models import AuditLog
    from backend.writes import apply_delete_transaction_or_pair

    w = write_world
    hidden = next(t.id for t in w.txs if t.acct == "A_priv")
    db = SessionLocal()
    try:
        with scope.as_user(w.uid["B"]):
            for tx_id in (hidden, MISSING_INT):
                with pytest.raises(scope.NotFound):
                    apply_delete_transaction_or_pair(db, tx_id, {"id": tx_id})
        assert not [o for o in db.new if isinstance(o, AuditLog)]
    finally:
        db.rollback()
        db.close()


def test_coupon_mask_in_chat_reads(write_world):
    """WR-04 (D-21): chat reads mask a legacy "Coupon <ticker>" merchant like GET /transactions does."""
    w = write_world
    ticker = w.event["B"][2]
    legacy = f"Coupon {ticker}"
    coupon, _ = _leg(w, 456_000, legacy, "dividend")
    day = {"period": "custom", "start_date": "1995-11-01", "end_date": "1995-11-01"}
    for v in ("A", "B", "C"):
        found = call_tool(w, v, "find_transactions", limit=50, **day)
        assert next(r for r in found["rows"] if r["id"] == coupon)["merchant"] == (
            legacy if v == "B" else "Investment income"), f"viewer {v}"
        probe = call_tool(w, v, "find_transactions", merchant=ticker, limit=50, **day)
        assert (coupon in [r["id"] for r in probe["rows"]]) is (v == "B"), f"viewer {v}"
        largest = call_tool(w, v, "largest_transactions", kind="income", limit=50, **day)
        assert (legacy in str(largest)) is (v == "B"), f"viewer {v}: {largest}"


def test_members_out_finds_the_owner_by_id():
    """WR-05: without ORDER BY, SQL may return a member's row first; the owner is picked by id."""
    from types import SimpleNamespace as NS

    from backend.main import _members_out

    rows = [NS(id=3, username="zz49 c", is_active=True), NS(id=1, username="zz49 a", is_active=True),
            NS(id=2, username="zz49 b", is_active=True)]
    db = NS(execute=lambda *a, **k: NS(all=lambda: rows))
    out = _members_out(db, NS(id=9, owner_user_id=1))
    assert out.owner.model_dump() == {"id": 1, "username": "zz49 a", "is_active": True}
    assert [m.model_dump() for m in out.members] == [
        {"id": 2, "username": "zz49 b", "is_active": True}, {"id": 3, "username": "zz49 c", "is_active": True}]


def test_share_race_is_a_422(authed, write_world, monkeypatch):
    """WR-06: two shares racing past the membership check hit the primary key; that answers 422, not 500."""
    from backend import main, writes

    def racing(db, account_id, user_id):  # the other request's INSERT lands between check and insert
        after = writes.apply_add_member(db, account_id, user_id)
        db.execute(text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                   {"a": account_id, "u": user_id})
        return after

    monkeypatch.setattr(main, "apply_add_member", racing)
    w = write_world
    acct = w.accts["A_priv"].id
    before = counts()
    refused(share(authed, w, "A", acct, "D"), SHARE_RACE)
    assert_unchanged(before, counts())


SHARING_CASE_IDS = (
    "test_share_then_member_sees_it", "test_share_owner_only", "test_share_refusals", "test_share_twice",
    "test_unshare_and_leave", "test_leave_keeps_records", "test_trade_lock", "test_coupon_guard", "test_members_list",
    "test_preview", "test_preview_zero_and_negative", "test_preview_usd_rate", "test_directory",
    "test_accounts_shared_with",
)
