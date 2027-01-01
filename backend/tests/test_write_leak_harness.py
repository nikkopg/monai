"""Write half of the two-user leak harness (Phase 49 D-01), committed red before any write-scoping code.

Signed in as B, each write is aimed at A's item by id and at an id that exists nowhere; the two
answers must be identical once the id is replaced by <id>, and the row counts of the owned
tables plus the target row must be the same afterwards (D-05). Writes naming an account or
platform the caller can't write answer like a never-existing name, or refuse with a reason.

A fresh world per case (`write_world`, function scope): in the red state a foreign write really
lands, so a shared module world would make later cases pass or fail for the wrong reason. The
extras (a transfer pair, a funded buy, an adjustment) come with it; the read harness never sees them.

Adding a case: write a function `(authed, w, monkeypatch) -> None` that makes its own asserts,
give it an id with a domain prefix (acct-, tx-, name-, inv-, imp-, cr02-, prop-, thread-,
tool-<name>, member-, wr04-) and append a WriteCase to ISOLATION_CASES (or MEMBER_CASES for a
write that must keep working). Classify the route in test_leak_harness.py (SCOPED_WRITE or
SCOPED_WRITE_TOOLS) naming the case ids. The harness is never made green by weakening it: a
later plan may fix a harness bug, never drop a case, a counted table or a parity check.
"""

import secrets
import uuid
from dataclasses import dataclass
from typing import Callable

import pytest
from sqlalchemy import text

from backend.db import engine
from backend.tests.leak_fixture import write_world  # noqa: F401  (fixture)
from backend.tests.test_leak_harness import (  # noqa: F401  (_no_price_refresh is an autouse fixture)
    MISSING_INT, _no_price_refresh, _parity, as_viewer, blob, call_tool, get,
)

COUNTED = (
    "accounts", "transactions", "platforms", "holdings", "portfolio_events", "closed_positions",
    "account_members", "audit_log", "proposals", "threads", "attachments",
)


def send(authed, w, v: str, method: str, path: str, **kw):
    """Any method as viewer v (session header plus the proxy key); `headers` adds to the session's."""
    headers = {**w.headers[v], **kw.pop("headers", {})}
    try:
        return authed.request(method, path, headers=headers, **kw)
    except Exception as e:  # an unhandled error in the app is a failed write, never a refusal
        while hasattr(e, "exceptions"):  # the ASGI task group wraps it
            e = e.exceptions[0]
        pytest.fail(f"{method} {path} crashed the app: {type(e).__name__}: {str(e)[:120]}")


def counts() -> dict:
    with engine.connect() as c:
        return {t: c.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in COUNTED}


def row(table: str, rid) -> dict | None:
    with engine.connect() as c:
        r = c.execute(text(f"SELECT * FROM {table} WHERE id = :i"), {"i": rid}).mappings().first()
    return dict(r) if r else None


def assert_unchanged(before: dict, after: dict) -> None:
    changed = {t: (before[t], after[t]) for t in before if before[t] != after[t]}
    assert not changed, f"a refused write changed row counts (before, after): {changed}"


@dataclass
class WriteCase:
    id: str
    run: Callable  # (authed, world, monkeypatch) -> None, asserts


def foreign_vs_missing(call: Callable, fid, table: str | None = None, mid=MISSING_INT) -> None:
    """`call(id)` sends one write as B. A's id and a missing id answer alike, and nothing changes."""
    before = counts()
    target = row(table, fid) if table else None
    f = call(fid)
    m = call(mid)
    _parity(f, fid, m, mid)
    assert_unchanged(before, counts())
    if table:
        assert row(table, fid) == target, f"the foreign write changed {table} {fid}"


TRADE_LOCK = "This is part of an investment trade; change it from the investment"
PAIR_LOCK = "This transfer touches an account you can't change"
SHARED_DELETE = "This account is shared with other people. Stop sharing it first"
FUNDING_REFUSED = "Pick one of your own platforms and an account you can use to pay for it"
APPROVER = "zz49-approver-key"


def refused(r, copy: str) -> None:
    """A 422 whose detail is exactly the UI-SPEC refusal copy."""
    assert r.status_code == 422, f"{r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:160]}"
    assert r.json()["detail"] == copy, f"detail {r.json()['detail']!r}"


def same_answer(r1, n1, r2, n2) -> None:
    """Two answers equal once each one's own name is replaced by <name>."""
    a, b = (r1.status_code, r1.text.replace(n1, "<name>")), (r2.status_code, r2.text.replace(n2, "<name>"))
    assert a == b, f"a hidden name must answer like a missing one: {a} vs {b}"


def ghost(w, what: str = "nowhere") -> str:
    return f"zz49 {what} {w.hex}"


def uniq_ticker() -> str:
    return f"ZZ49{secrets.token_hex(3).upper()}"


def tx_id(w, key: str) -> int:
    return next(t.id for t in w.txs if t.acct == key)


def holding_id(w, v: str) -> int:
    h = next(h for h in w.holds if h.platform == v and not h.shared_ticker)
    with engine.connect() as c:
        return c.execute(text("SELECT id FROM holdings WHERE ticker = :t AND platform_id = :p"),
                         {"t": h.ticker, "p": w.platform_id[v]}).scalar_one()


def own_platform_with_holding(w) -> int:
    """A second platform of B's with one holding, so a delete with reassign_to has something to move."""
    with engine.begin() as c:
        pid = c.execute(
            text("INSERT INTO platforms (name, kind, currency, owner_user_id) "
                 "VALUES (:n, 'test', 'IDR', :o) RETURNING id"),
            {"n": ghost(w, "own plat"), "o": w.uid["B"]}).scalar_one()
        c.execute(
            text("INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id) "
                 "VALUES (:t, 1, 1000, 'IDR', 'other', :p)"),
            {"t": f"ZZ49R{w.hex.upper()}", "p": pid})
    return pid


def tx_body(w, account: str) -> dict:
    return {"date": "1995-10-10T12:00:00", "amount": "-5000", "account": account}


# ---------------------------------------------------------------------------
# acct-: accounts (49-02)
# ---------------------------------------------------------------------------


def acct_put_foreign(authed, w, mp):
    body = {"name": f"zz49 renamed {w.hex}"}
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PUT", f"/accounts/{i}", json=body), w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def acct_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/accounts/{i}"), w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def acct_adjust_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/accounts/{i}/adjust-balance", json={"target_balance": "500000"}),
        w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def acct_delete_reassign_foreign_target(authed, w, mp):
    own = w.accts["B_priv"].id  # B's own account carries records, so the delete takes the reassign path
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/accounts/{own}", params={"reassign_to": i}),
        w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def acct_member_rename(authed, w, mp):
    shared = w.accts["shared"].id
    before, target = counts(), row("accounts", shared)
    refused(send(authed, w, "B", "PUT", f"/accounts/{shared}", json={"name": ghost(w, "rename")}),
            "Only the account's owner can rename it")
    assert_unchanged(before, counts())
    assert row("accounts", shared) == target


def acct_member_currency(authed, w, mp):
    shared = w.accts["shared"].id
    before, target = counts(), row("accounts", shared)
    refused(send(authed, w, "B", "PUT", f"/accounts/{shared}", json={"currency": "USD"}),
            "Only the account's owner can change its currency")
    assert_unchanged(before, counts())
    assert row("accounts", shared) == target


def acct_member_delete(authed, w, mp):
    shared = w.accts["shared"].id
    before, target = counts(), row("accounts", shared)
    refused(send(authed, w, "B", "DELETE", f"/accounts/{shared}"), "Only the account's owner can delete it")
    assert_unchanged(before, counts())
    assert row("accounts", shared) == target


def acct_owner_delete_shared(authed, w, mp):
    shared = w.accts["shared"].id
    before, target = counts(), row("accounts", shared)
    refused(send(authed, w, "A", "DELETE", f"/accounts/{shared}"), SHARED_DELETE)
    refused(send(authed, w, "A", "DELETE", f"/accounts/{shared}", params={"reassign_to": w.accts["A_same"].id}),
            SHARED_DELETE)
    assert_unchanged(before, counts())
    assert row("accounts", shared) == target


def acct_type_change_shared(authed, w, mp):
    shared = w.accts["shared"].id
    before, target = counts(), row("accounts", shared)
    refused(send(authed, w, "A", "PUT", f"/accounts/{shared}", json={"type": "investment"}),
            "A shared account has to stay a bank or cash account")
    assert_unchanged(before, counts())
    assert row("accounts", shared) == target


def acct_create_hidden_name(authed, w, mp):
    hidden = w.accts["A_priv"]
    before, target = counts(), row("accounts", hidden.id)
    r = send(authed, w, "B", "POST", "/accounts", json={"name": hidden.name})
    assert r.status_code == 201, f"B can name an account like one B can't see: {r.status_code} {r.text[:160]}"
    mine = row("accounts", r.json()["id"])
    assert mine["owner_user_id"] == w.uid["B"] and mine["id"] != hidden.id
    assert counts()["accounts"] == before["accounts"] + 1
    assert row("accounts", hidden.id) == target


def acct_create_visible_name_ci(authed, w, mp):
    before = counts()
    r = send(authed, w, "B", "POST", "/accounts", json={"name": w.accts["shared"].name.upper()})
    assert r.status_code == 422, f"a name B already sees, in another case, is refused: {r.status_code} {r.text[:160]}"
    assert r.json()["detail"]
    assert_unchanged(before, counts())


# ---------------------------------------------------------------------------
# tx-: records by id, bulk ids, trade and transfer locks (49-03)
# ---------------------------------------------------------------------------


def tx_put_foreign(authed, w, mp):
    body = {"merchant": f"zz49 edited {w.hex}"}
    t = tx_id(w, "A_priv")
    foreign_vs_missing(lambda i: send(authed, w, "B", "PUT", f"/transactions/{i}", json=body), t, "transactions", mid=MISSING_INT)


def tx_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/transactions/{i}"), tx_id(w, "A_priv"), "transactions", mid=MISSING_INT)


def tx_bulk_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/transactions/bulk-delete", json={"ids": [i]}),
        tx_id(w, "A_priv"), "transactions", mid=MISSING_INT)


def tx_bulk_recat_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/transactions/bulk-recategorize",
                       json={"ids": [i], "category": w.category}),
        tx_id(w, "A_priv"), "transactions", mid=MISSING_INT)


def tx_delete_hidden_pair(authed, w, mp):
    out_leg, in_leg = w.extras.pair_ids  # C sees only the shared leg of A's transfer
    before = counts()
    refused(send(authed, w, "C", "DELETE", f"/transactions/{in_leg}"), PAIR_LOCK)
    assert_unchanged(before, counts())
    assert row("transactions", out_leg) and row("transactions", in_leg), "both legs remain"


def tx_edit_trade_leg(authed, w, mp):
    cash = w.extras.trade[0]
    before, target = counts(), row("transactions", cash)
    refused(send(authed, w, "C", "PUT", f"/transactions/{cash}", json={"merchant": ghost(w, "edit")}), TRADE_LOCK)
    assert_unchanged(before, counts())
    assert row("transactions", cash) == target


def tx_delete_trade_leg(authed, w, mp):
    cash = w.extras.trade[0]
    before, target = counts(), row("transactions", cash)
    refused(send(authed, w, "C", "DELETE", f"/transactions/{cash}"), TRADE_LOCK)
    assert_unchanged(before, counts())
    assert row("transactions", cash) == target


def tx_bulk_delete_trade_leg(authed, w, mp):
    cash = w.extras.trade[0]
    before, target = counts(), row("transactions", cash)
    r = send(authed, w, "C", "POST", "/transactions/bulk-delete", json={"ids": [cash]})
    assert r.status_code == 200, r.text[:160]
    assert r.json()["deleted"] == [] and r.json()["skipped"] == [{"id": cash, "reason": TRADE_LOCK}], r.text[:200]
    assert_unchanged(before, counts())
    assert row("transactions", cash) == target


# ---------------------------------------------------------------------------
# name-: a write naming an account the caller can't see or sees twice (49-03)
# ---------------------------------------------------------------------------


def tx_bulk_recat_coupon_leg(authed, w, mp):
    """A coupon leg is a trade leg too: C (a member, not the platform's owner) can't recategorize it."""
    with engine.begin() as c:
        cash = c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
                 "created_by_user_id) VALUES ('1995-09-10 12:00', 1000, 'IDR', 'Investment income', :m, :a, false, :cb) "
                 "RETURNING id"),
            {"m": f"zz49 coupon {w.hex}", "a": w.accts["shared"].id, "cb": w.uid["B"]}).scalar_one()
        c.execute(
            text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, currency, "
                 "transaction_id, source_account_id) VALUES ('1995-09-10', :t, 'dividend', 1, 1000, :p, 'IDR', :tx, :s)"),
            {"t": w.event["B"][2], "p": w.platform_id["B"], "tx": cash, "s": w.accts["shared"].id})
    before, target = counts(), row("transactions", cash)
    r = send(authed, w, "C", "POST", "/transactions/bulk-recategorize", json={"ids": [cash], "category": w.category})
    assert r.status_code == 200, r.text[:160]
    assert r.json()["recategorized"] == [] and r.json()["skipped"] == [{"id": cash, "reason": TRADE_LOCK}], r.text[:200]
    assert_unchanged(before, counts())
    assert row("transactions", cash) == target


def name_tx_hidden(authed, w, mp):
    hidden, a_id = w.accts["A_priv"].name, w.accts["A_priv"].id
    a_rows = row("accounts", a_id), counts()["transactions"]
    r1 = send(authed, w, "B", "POST", "/transactions", json=tx_body(w, hidden))
    r2 = send(authed, w, "B", "POST", "/transactions", json=tx_body(w, ghost(w)))
    assert (r1.status_code, sorted(r1.json())) == (r2.status_code, sorted(r2.json())), (r1.text[:160], r2.text[:160])
    assert r1.status_code == 201
    landed = row("accounts", r1.json()["account_id"])
    assert landed["owner_user_id"] == w.uid["B"] and landed["id"] != a_id and landed["name"] == hidden
    assert row("accounts", a_id) == a_rows[0]
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM transactions WHERE account_id = :a"),
                         {"a": a_id}).scalar_one() == sum(t.acct == "A_priv" for t in w.txs) + 1  # the pair leg


def name_tx_ambiguous(authed, w, mp):
    before = counts()  # B sees the shared account and its own account of the same name
    r = send(authed, w, "B", "POST", "/transactions", json=tx_body(w, w.accts["shared"].name))
    assert r.status_code == 422 and r.json()["detail"], f"{r.status_code} {r.text[:160]}"
    assert_unchanged(before, counts())


def name_transfer_hidden(authed, w, mp):
    own, hidden, nothing = w.accts["B_priv"].name, w.accts["A_priv"].name, ghost(w)
    before = counts()

    def go(to):
        return send(authed, w, "B", "POST", "/transactions/transfer",
                    json={"from_account": own, "to_account": to, "amount": "1000"})

    r1, r2 = go(hidden), go(nothing)
    same_answer(r1, hidden, r2, nothing)
    assert r1.status_code == 422, f"a transfer needs both accounts to exist: {r1.status_code} {r1.text[:160]}"
    assert_unchanged(before, counts())


def name_funded_buy_hidden(authed, w, mp):
    hidden, nothing = w.accts["A_priv"].name, ghost(w)
    before = counts()

    def go(name):
        return send(authed, w, "B", "POST", "/portfolio-events/funded-buy", json={
            "source_account_name": name, "platform_id": w.platform_id["B"], "ticker": uniq_ticker(),
            "quantity": "1", "price": "1000", "cash_amount": "1000"})

    r1, r2 = go(hidden), go(nothing)
    same_answer(r1, hidden, r2, nothing)
    assert r1.status_code == 422, f"{r1.status_code} {r1.text[:160]}"
    assert_unchanged(before, counts())


# ---------------------------------------------------------------------------
# inv-: platforms, holdings, events, funded trades, closed positions, prices (49-04)
# ---------------------------------------------------------------------------


def inv_platform_put_foreign(authed, w, mp):
    body = {"name": f"zz49 renamed {w.hex}"}
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PUT", f"/platforms/{i}", json=body), w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_platform_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/platforms/{i}"), w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_platform_reassign_foreign_target(authed, w, mp):
    own = own_platform_with_holding(w)
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/platforms/{own}", params={"reassign_to": i}),
        w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_holding_post_foreign_platform(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/holdings", json={
            "ticker": uniq_ticker(), "quantity": "1", "avg_cost": "1000", "platform_id": i}),
        w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_holding_put_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PUT", f"/holdings/{i}", json={"quantity": "9"}),
        holding_id(w, "A"), "holdings", mid=MISSING_INT)


def inv_holding_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/holdings/{i}"), holding_id(w, "A"), "holdings", mid=MISSING_INT)


def inv_holding_coupon_foreign_account(authed, w, mp):
    def go(i):
        return send(authed, w, "B", "POST", "/holdings", json={
            "ticker": uniq_ticker(), "quantity": "1", "avg_cost": "1000", "platform_id": w.platform_id["B"],
            "asset_type": "bond",
            "bond": {"rate": "5.00", "pay_day": 15, "maturity_date": "2099-01-15", "coupon_account_id": i}})

    foreign_vs_missing(go, w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def inv_event_post_foreign_platform(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/portfolio-events", json={
            "ticker": w.event["A"][2], "event_type": "dividend", "quantity": "1", "price": "1000",
            "date": "1995-06-06", "platform_id": i}),
        w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_event_put_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PUT", f"/portfolio-events/{i}", json={"price": "5000"}),
        w.event["A"][0], "portfolio_events", mid=MISSING_INT)


def inv_event_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/portfolio-events/{i}"), w.event["A"][0], "portfolio_events", mid=MISSING_INT)


def inv_funded_buy_foreign_platform(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/portfolio-events/funded-buy", json={
            "source_account_name": w.accts["B_priv"].name, "platform_id": i, "ticker": uniq_ticker(),
            "quantity": "1", "price": "1000", "cash_amount": "1000"}),
        w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_funded_sell_foreign_platform(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", "/portfolio-events/funded-sell", json={
            "source_account_name": w.accts["B_priv"].name, "platform_id": i, "ticker": w.event["A"][2],
            "quantity": "1", "price": "1000", "cash_amount": "1000"}),
        w.platform_id["A"], "platforms", mid=MISSING_INT)


def inv_closed_put_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PUT", f"/closed-positions/{i}", json={"realized_pnl": "12345"}),
        w.closed["A"][0], "closed_positions", mid=MISSING_INT)


def inv_closed_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/closed-positions/{i}"), w.closed["A"][0], "closed_positions", mid=MISSING_INT)


def inv_platform_create(authed, w, mp):
    name = ghost(w, "new plat")
    r = send(authed, w, "B", "POST", "/platforms", json={"name": name})
    assert r.status_code == 201, r.text[:160]
    assert row("platforms", r.json()["id"])["owner_user_id"] == w.uid["B"]
    assert name not in blob(get(authed, w, "A", "/platforms").json()), "A must not see B's new platform"


def inv_price_override(authed, w, mp):
    def a_view():
        body = get(authed, w, "A", "/investments/summary").json()
        h = next(h for g in body["groups"] for h in g["holdings"] if h["ticker"] == w.shared_ticker)
        return h["current_price"], h["price_source"]

    before = a_view()
    r = send(authed, w, "B", "POST", "/prices/override", json={"ticker": w.shared_ticker, "price": "123456"})
    assert r.status_code == 200, r.text[:160]
    assert a_view() == before, "B's manual price must not change A's valuation"


# ---------------------------------------------------------------------------
# imp-, cr02-: CSV import and attachment upload (49-05)
# ---------------------------------------------------------------------------


def _csv(w, account: str) -> bytes:
    head = "account;category;currency;amount;type;note;date;transfer"
    return f"{head}\n{account};{w.category};IDR;-1000;Expenses;zz49 import {w.hex};1995-05-05;false\n".encode()


def _import(authed, w, v: str, account: str):
    return send(authed, w, v, "POST", "/import", files={"file": ("zz49.csv", _csv(w, account), "text/csv")})


def imp_shared_name(authed, w, mp):
    before = counts()
    r = _import(authed, w, "C", w.accts["shared"].name)  # C is a member, not the owner
    assert r.status_code == 422 and w.accts["shared"].name in r.text, f"{r.status_code} {r.text[:160]}"
    assert_unchanged(before, counts())


def imp_hidden_name(authed, w, mp):
    hidden = w.accts["A_priv"]
    a_txs = sum(t.acct == "A_priv" for t in w.txs)
    r = _import(authed, w, "B", hidden.name)
    assert r.status_code == 200 and r.json()["inserted"] == 1, r.text[:160]
    with engine.connect() as c:
        owners = {o for (o,) in c.execute(text("SELECT owner_user_id FROM accounts WHERE name = :n"),
                                          {"n": hidden.name})}
        n = c.execute(text("SELECT COUNT(*) FROM transactions WHERE account_id = :a"), {"a": hidden.id}).scalar_one()
    assert owners == {w.uid["A"], w.uid["B"]}, "B gets an account of its own, A's stays"
    assert n == a_txs + 1  # only the transfer's leg; no imported row


def imp_shared_name_case(authed, w, mp):
    before = counts()
    shared = w.accts["shared"].name
    r = _import(authed, w, "C", shared.upper())  # the match is case-blind for a shared account
    assert r.status_code == 422 and f"'{shared.upper()}' is shared with you" in r.json()["detail"], r.text[:160]
    assert_unchanged(before, counts())


def imp_two_shared_names(authed, w, mp):
    with engine.begin() as c:  # C now sees A's private account as well
        c.execute(text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                  {"a": w.accts["A_priv"].id, "u": w.uid["C"]})
    names = sorted([w.accts["shared"].name, w.accts["A_priv"].name])
    head = "account;category;currency;amount;type;note;date;transfer"
    body = "".join(f"{n};{w.category};IDR;-1000;Expenses;zz49 import {w.hex};1995-05-05;false\n"
                   for n in reversed(names))
    before = counts()
    r = send(authed, w, "C", "POST", "/import", files={"file": ("zz49.csv", f"{head}\n{body}".encode(), "text/csv")})
    assert r.status_code == 422 and r.json()["detail"].startswith(f"'{names[0]}' is shared with you"), r.text[:200]
    assert_unchanged(before, counts())


def imp_own(authed, w, mp):
    name = ghost(w, "fresh import")
    r = _import(authed, w, "C", name)
    assert r.status_code == 200 and r.json()["inserted"] == 1, r.text[:160]
    with engine.connect() as c:
        acct = c.execute(text("SELECT id, owner_user_id, currency FROM accounts WHERE name = :n"),
                         {"n": name}).one()
        n = c.execute(text("SELECT COUNT(*) FROM transactions WHERE account_id = :a"), {"a": acct.id}).scalar_one()
    assert acct.owner_user_id == w.uid["C"] and acct.currency == "IDR" and n == 1


def _stub_ingest(mp) -> None:
    from backend import attachments_api
    from backend.attachments import Parsed

    async def fake(data, **kw):
        return Parsed("csv", "ok", [], "", {})

    mp.setattr(attachments_api, "ingest", fake)  # no parser or model runs


def _upload(authed, w, v: str, tid, account_id):
    from backend.tests import doc_fixtures as fx

    return send(authed, w, v, "POST", f"/threads/{tid}/attachments",
                files={"file": ("zz49.csv", fx.GENERIC_ID_CSV.encode(), "application/octet-stream")},
                data={"account_id": str(account_id)})


def cr02_account(authed, w, mp):
    _stub_ingest(mp)
    foreign_vs_missing(lambda i: _upload(authed, w, "B", uuid.uuid4(), i), w.accts["A_priv"].id, "accounts", mid=MISSING_INT)


def cr02_thread(authed, w, mp):
    _stub_ingest(mp)
    a_tid = w.thread["A"][0]
    before, thread = counts(), row("threads", a_tid)
    with engine.connect() as c:
        msgs = c.execute(text("SELECT COUNT(*) FROM messages WHERE thread_id = :t"), {"t": a_tid}).scalar_one()
    r = _upload(authed, w, "B", a_tid, w.accts["B_priv"].id)
    assert r.status_code == 404, f"B can't add a file to A's thread: {r.status_code} {r.text[:160]}"
    assert_unchanged(before, counts())
    assert row("threads", a_tid) == thread
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM messages WHERE thread_id = :t"), {"t": a_tid}).scalar_one() == msgs
    fresh = uuid.uuid4()  # a new client uuid still starts B's own thread
    r2 = _upload(authed, w, "B", fresh, w.accts["B_priv"].id)
    assert r2.status_code == 200, r2.text[:160]
    assert row("threads", fresh)["user_id"] == w.uid["B"]


# ---------------------------------------------------------------------------
# prop-: a proposal by id answers like a random uuid (the audience rule is Phase 50)
# ---------------------------------------------------------------------------


def _approver(mp) -> dict:
    import backend.auth as auth

    mp.setattr(auth, "_CONFIGURED_APPROVER_KEY", APPROVER)
    return {"MONAI_APPROVER_KEY": APPROVER}


def prop_approve_foreign(authed, w, mp):
    h = _approver(mp)
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/proposals/{i}/approve", headers=h),
        w.proposal["A"][0], "proposals", mid=uuid.uuid4())


def prop_reject_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/proposals/{i}/reject"),
        w.proposal["A"][0], "proposals", mid=uuid.uuid4())


def prop_skip_row_foreign(authed, w, mp):
    h = _approver(mp)
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PATCH", f"/proposals/{i}/rows/0", json={"skip": True}, headers=h),
        w.proposal["A"][0], "proposals", mid=uuid.uuid4())


def prop_confirm_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/proposals/{i}/confirm", json={"token": "zz49-wrong"}),
        w.proposal["A"][0], "proposals", mid=uuid.uuid4())


def cr02_upload_recheck(authed, w, mp):
    """C's statement sits on C's thread against the shared account; C leaves it; no proposal can follow."""
    from backend import tools
    from backend.attachments import Parsed, store
    from backend.chat_tools import propose_statement_rows
    from backend.db import SessionLocal
    from backend.mcp_writes import BatchRefused, UploadRow, propose_batch

    shared = w.accts["shared"]
    with engine.begin() as c:  # C owns no thread in the world
        tid = c.execute(text("INSERT INTO threads (title, user_id) VALUES (:t, :u) RETURNING id"),
                        {"t": ghost(w, "c thread"), "u": w.uid["C"]}).scalar_one()
    row_ = {"date": "1995-05-05", "amount": "-1000", "merchant": f"zz49 stmt {w.hex}", "notes": None,
            "category": None, "raw_line": None, "llm_read": False, "assumptions": []}
    with SessionLocal() as db:
        att = store(db, thread_id=tid, filename="zz49.csv", mime="text/csv", kind="csv", data=b"x",
                    parsed=Parsed("csv", "ok", [row_], "", {}), account_id=shared.id)
        att_id = str(att.id)
        db.commit()
    with engine.begin() as c:  # C leaves the shared account
        c.execute(text("DELETE FROM account_members WHERE account_id = :a AND user_id = :u"),
                  {"a": shared.id, "u": w.uid["C"]})
    before = counts()
    tok = tools.CURRENT_THREAD_ID.set(tid)
    try:
        with as_viewer(w, "C"):
            res = propose_statement_rows(attachment_id=att_id)
    finally:
        tools.CURRENT_THREAD_ID.reset(tok)
    assert "error" in res, blob(res)[:160]
    assert_unchanged(before, counts())
    with SessionLocal() as db, as_viewer(w, "C"):  # the batch's own re-check refuses it too
        with pytest.raises(BatchRefused):
            propose_batch(db, [UploadRow(date="1995-05-05", amount="-1000", account=shared.name)],
                          channel="upload", account=(shared.id, shared.name, "IDR"),
                          provenance={"source": "upload:csv"}, attachment={"id": att_id})
    assert_unchanged(before, counts())


# ---------------------------------------------------------------------------
# thread-: the four thread write routes (already scoped by Phase 47/48)
# ---------------------------------------------------------------------------


def thread_patch_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "PATCH", f"/threads/{i}", json={"title": ghost(w, "title")}),
        w.thread["A"][0], "threads", mid=uuid.uuid4())


def thread_delete_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "DELETE", f"/threads/{i}"), w.thread["A"][0], "threads", mid=uuid.uuid4())


def thread_compact_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/threads/{i}/compact"),
        w.thread["A"][0], "threads", mid=uuid.uuid4())


def thread_clear_foreign(authed, w, mp):
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/threads/{i}/clear"), w.thread["A"][0], "threads", mid=uuid.uuid4())


# ---------------------------------------------------------------------------
# tool-: the confirm-before-write tools, called as B (D-24); propose_merge_category and
# propose_rename_category are PENDING 51 (D-25)
# ---------------------------------------------------------------------------


def _shape(res: dict, rid) -> object:
    return blob(res).replace(str(rid), "<id>") if "error" in res else sorted(res)


def tool_parity(w, tool: str, kw: Callable, fid, mid=MISSING_INT, *, refuses: bool = True) -> None:
    """B calls `tool(**kw(id))` on A's id (or name) and on one that exists nowhere: the same answer
    once the id is replaced. With `refuses`, both are errors and no proposal row appears."""
    p0 = counts()["proposals"]
    f = call_tool(w, "B", tool, **kw(fid))
    p1 = counts()["proposals"]
    m = call_tool(w, "B", tool, **kw(mid))
    p2 = counts()["proposals"]
    assert _shape(f, fid) == _shape(m, mid), f"{tool}: foreign {blob(f)[:160]} vs missing {blob(m)[:160]}"
    assert p1 - p0 == p2 - p1, f"{tool}: the foreign call made {p1 - p0} proposal(s), the missing one {p2 - p1}"
    if refuses:
        assert "error" in m and p1 == p0, f"{tool}: a missing id must be refused without a proposal"


def tool_propose_edit_transaction(authed, w, mp):
    tool_parity(w, "propose_edit_transaction", lambda i: {"transaction_id": i, "merchant": ghost(w, "edit")},
                tx_id(w, "A_priv"), mid=MISSING_INT)


def tool_propose_delete_transaction(authed, w, mp):
    tool_parity(w, "propose_delete_transaction", lambda i: {"transaction_id": i}, tx_id(w, "A_priv"), mid=MISSING_INT)


def tool_propose_edit_account(authed, w, mp):
    tool_parity(w, "propose_edit_account", lambda i: {"account_id": i, "name": ghost(w, "edit")},
                w.accts["A_priv"].id, mid=MISSING_INT)


def tool_propose_delete_account(authed, w, mp):
    tool_parity(w, "propose_delete_account", lambda i: {"account_id": i}, w.accts["A_priv"].id, mid=MISSING_INT)


def tool_propose_add_balance_adjustment(authed, w, mp):
    tool_parity(w, "propose_add_balance_adjustment", lambda i: {"account_id": i, "target_balance": 1000},
                w.accts["A_priv"].id, mid=MISSING_INT)


def tool_propose_edit_holding(authed, w, mp):
    tool_parity(w, "propose_edit_holding", lambda i: {"holding_id": i, "quantity": 9}, holding_id(w, "A"), mid=MISSING_INT)


def tool_propose_delete_holding(authed, w, mp):
    tool_parity(w, "propose_delete_holding", lambda i: {"holding_id": i}, holding_id(w, "A"), mid=MISSING_INT)


def tool_propose_add_holding(authed, w, mp):
    tool_parity(w, "propose_add_holding",
                lambda i: {"ticker": uniq_ticker(), "quantity": 1, "avg_cost": 1000, "platform_id": i},
                w.platform_id["A"], mid=MISSING_INT)


def tool_propose_add_funded_buy(authed, w, mp):
    tool_parity(w, "propose_add_funded_buy", lambda i: {
        "source_account_name": w.accts["B_priv"].name, "platform_id": i, "ticker": uniq_ticker(),
        "quantity": 1, "price": 1000, "cash_amount": 1000}, w.platform_id["A"], mid=MISSING_INT)


def tool_propose_add_funded_sell(authed, w, mp):
    tool_parity(w, "propose_add_funded_sell", lambda i: {
        "source_account_name": w.accts["B_priv"].name, "platform_id": i, "ticker": w.event["A"][2],
        "quantity": 1, "price": 1000, "cash_amount": 1000}, w.platform_id["A"], mid=MISSING_INT)


def tool_propose_add_trades(authed, w, mp):  # platforms are named: A's reads like a never-existing one
    from backend.db import get_session_sync
    from backend.models import Platform

    with get_session_sync() as db:
        foreign = db.get(Platform, w.platform_id["A"]).name
    tool_parity(w, "propose_add_trades", lambda n: {"rows": [{
        "date": "1995-10-10", "side": "buy", "platform": n, "ticker": uniq_ticker(), "quantity": 1,
        "price": 1000, "account": w.accts["B_priv"].name, "cash_amount": 1000}]}, foreign, ghost(w))


def tool_propose_add_transaction(authed, w, mp):  # a hidden name reads like a never-existing one
    tool_parity(w, "propose_add_transaction",
                lambda n: {"date": "1995-10-10", "amount": -5000, "account": n},
                w.accts["A_priv"].name, ghost(w), refuses=False)


def tool_propose_add_transfer(authed, w, mp):
    tool_parity(w, "propose_add_transfer",
                lambda n: {"from_account": w.accts["B_priv"].name, "to_account": n, "amount": 1000},
                w.accts["A_priv"].name, ghost(w), refuses=False)


def tool_propose_add_account(authed, w, mp):  # a proposal is made, exactly as for a never-existing name
    tool_parity(w, "propose_add_account", lambda n: {"name": n}, w.accts["A_priv"].name, ghost(w), refuses=False)


def wr04_funded_tool(authed, w, mp):
    from sqlalchemy.exc import MultipleResultsFound

    same = w.accts["B_same"].name  # A owns an account with this very name too
    try:
        res = call_tool(w, "B", "propose_add_funded_buy", source_account_name=same,
                        platform_id=w.platform_id["B"], ticker=uniq_ticker(), quantity=1, price=1000,
                        cash_amount=1000)
    except MultipleResultsFound:
        pytest.fail("a same-name pair must refuse with an error, not raise MultipleResultsFound (WR-04)")
    assert isinstance(res, dict)


# ---------------------------------------------------------------------------
# member-: writes that must keep working on a shared account (SHARE-02 guards)
# ---------------------------------------------------------------------------


def member_edit_record(authed, w, mp):
    t = tx_id(w, "shared")
    new = ghost(w, "edited")
    r = send(authed, w, "B", "PUT", f"/transactions/{t}", json={"merchant": new})
    assert r.status_code == 200, r.text[:160]
    assert row("transactions", t)["merchant"] == new


def member_delete_record(authed, w, mp):
    t = tx_id(w, "shared")
    r = send(authed, w, "B", "DELETE", f"/transactions/{t}")
    assert r.status_code == 200, r.text[:160]
    assert row("transactions", t) is None


def member_adjust_balance(authed, w, mp):
    shared = w.accts["shared"].id
    clash = w.accts["B_clash"].id  # an adjustment still finds its account by name: drop B's same-name twin first
    with engine.begin() as c:
        c.execute(text("DELETE FROM transactions WHERE account_id = :a"), {"a": clash})
        c.execute(text("DELETE FROM accounts WHERE id = :a"), {"a": clash})
    with engine.connect() as c:
        now = c.execute(text("SELECT SUM(amount) FROM transactions WHERE account_id = :a"),
                        {"a": shared}).scalar_one()
    r = send(authed, w, "B", "POST", f"/accounts/{shared}/adjust-balance", json={"target_balance": str(now + 1000)})
    assert r.status_code == 201, r.text[:160]
    made = row("transactions", r.json()["transaction_id"])
    assert made["created_by_user_id"] == w.uid["B"] and made["category"] == "Adjustment"


def member_delete_record_c(authed, w, mp):
    t = tx_id(w, "shared")
    r = send(authed, w, "C", "DELETE", f"/transactions/{t}")
    assert r.status_code == 200, r.text[:160]
    assert row("transactions", t) is None


def member_last_write_wins(authed, w, mp):
    t = tx_id(w, "shared")
    first, second = ghost(w, "first"), ghost(w, "second")
    audits = lambda: counts()["audit_log"]  # noqa: E731
    a0 = audits()
    assert send(authed, w, "B", "PUT", f"/transactions/{t}", json={"merchant": first}).status_code == 200
    assert send(authed, w, "C", "PUT", f"/transactions/{t}", json={"merchant": second}).status_code == 200
    r = row("transactions", t)
    assert r["merchant"] == second and r["updated_by_user_id"] == w.uid["C"], r
    assert audits() - a0 == 2, "one audit row per edit"


def member_delete_twice(authed, w, mp):
    t = tx_id(w, "shared")
    assert send(authed, w, "C", "DELETE", f"/transactions/{t}").status_code == 200
    again = send(authed, w, "C", "DELETE", f"/transactions/{t}")
    missing = send(authed, w, "C", "DELETE", f"/transactions/{MISSING_INT}")
    assert again.status_code == 404
    _parity(again, t, missing, MISSING_INT)


def member_trade_owner_edit(authed, w, mp):
    cash = w.extras.trade[0]  # B owns the platform of this funded buy, so B moves its cash leg
    new = ghost(w, "note")
    r = send(authed, w, "B", "PUT", f"/transactions/{cash}", json={"notes": new})
    assert r.status_code == 200, r.text[:160]
    assert row("transactions", cash)["notes"] == new


def member_pair_both_writable(authed, w, mp):
    out_leg, in_leg = w.extras.pair_ids  # A's private account and the shared one: both writable for A
    before = counts()
    r = send(authed, w, "A", "DELETE", f"/transactions/{in_leg}")
    assert r.status_code == 200 and sorted(r.json()["deleted_ids"]) == sorted((out_leg, in_leg)), r.text[:160]
    assert row("transactions", out_leg) is None and row("transactions", in_leg) is None
    assert counts()["transactions"] == before["transactions"] - 2


def member_coupon_account_shared(authed, w, mp):
    r = send(authed, w, "B", "POST", "/holdings", json={
        "ticker": uniq_ticker(), "quantity": "1", "avg_cost": "1000", "platform_id": w.platform_id["B"],
        "asset_type": "bond",
        "bond": {"rate": "5.00", "pay_day": 15, "maturity_date": "2099-01-15",
                 "coupon_account_id": w.accts["shared"].id}})
    assert r.status_code == 201, r.text[:160]
    assert row("holdings", r.json()["id"])["coupon_account_id"] == w.accts["shared"].id


def _trade_payload(w, ticker: str, source: str) -> dict:
    return {"source_account_name": source, "platform_id": w.platform_id["B"], "ticker": ticker,
            "quantity": "1", "price": "1000", "cash_amount": "1000"}


def _unclash_shared_name(w) -> str:
    """B sees two accounts called like the shared one, so a name can't pick it; rename B's twin."""
    with engine.begin() as c:
        c.execute(text("UPDATE accounts SET name = :n WHERE id = :i"),
                  {"n": ghost(w, "twin"), "i": w.accts["B_clash"].id})
    return w.accts["shared"].name


def member_funded_buy_shared(authed, w, mp):
    shared = w.accts["shared"].id
    r = send(authed, w, "B", "POST", "/portfolio-events/funded-buy",
             json=_trade_payload(w, w.event["B"][2], _unclash_shared_name(w)))
    assert r.status_code == 201, r.text[:160]
    leg, ev = row("transactions", r.json()["transaction_id"]), row("portfolio_events", r.json()["portfolio_event_id"])
    assert leg["account_id"] == shared and leg["amount"] < 0
    assert ev["platform_id"] == w.platform_id["B"] and ev["source_account_id"] == shared


def member_funded_sell_shared(authed, w, mp):
    shared = w.accts["shared"].id
    r = send(authed, w, "B", "POST", "/portfolio-events/funded-sell",
             json=_trade_payload(w, w.event["B"][2], _unclash_shared_name(w)))
    assert r.status_code == 201, r.text[:160]
    leg, ev = row("transactions", r.json()["transaction_id"]), row("portfolio_events", r.json()["portfolio_event_id"])
    assert leg["account_id"] == shared and leg["amount"] > 0
    assert ev["platform_id"] == w.platform_id["B"] and ev["source_account_id"] == shared


def inv_event_edit_after_leave(authed, w, mp):
    cash, ev_id, _ = w.extras.trade  # B's funded buy from the shared account
    with engine.begin() as c:  # B leaves the shared account
        c.execute(text("DELETE FROM account_members WHERE account_id = :a AND user_id = :u"),
                  {"a": w.accts["shared"].id, "u": w.uid["B"]})
    before, event, leg = counts(), row("portfolio_events", ev_id), row("transactions", cash)
    refused(send(authed, w, "B", "PUT", f"/portfolio-events/{ev_id}", json={"price": "5000"}), FUNDING_REFUSED)
    refused(send(authed, w, "B", "DELETE", f"/portfolio-events/{ev_id}"), FUNDING_REFUSED)
    assert_unchanged(before, counts())
    assert row("portfolio_events", ev_id) == event and row("transactions", cash) == leg


def inv_coupon_shared_merchant(authed, w, mp):
    from backend import scope
    from backend.db import SessionLocal
    from backend.writes import COUPON_CATEGORY, apply_add_coupon

    ticker, pid = w.event["B"][2], w.platform_id["B"]
    _unclash_shared_name(w)  # the coupon's cash leg resolves its account by name

    def coupon(account_id: int) -> dict:
        with SessionLocal() as db, scope.as_user(w.uid["B"]):
            res = apply_add_coupon(db, {"account_id": account_id, "ticker": ticker, "platform_id": pid,
                                        "amount": "5000", "date": "1995-11-11"})
            tx = res["transaction"]
            out = {"merchant": tx.merchant, "account_id": tx.account_id}
            db.commit()
        return out

    shared = coupon(w.accts["shared"].id)
    assert shared == {"merchant": COUPON_CATEGORY, "account_id": w.accts["shared"].id}
    assert ticker not in shared["merchant"]
    assert coupon(w.accts["B_priv"].id)["merchant"] == f"Coupon {ticker}"


def _cases(*fns) -> list:
    return [WriteCase(f.__name__.replace("_", "-", 1).replace("_", "-") if not f.__name__.startswith("tool_")
                      else "tool-" + f.__name__[5:], f) for f in fns]


ISOLATION_CASES: list = _cases(
    acct_put_foreign, acct_delete_foreign, acct_adjust_foreign, acct_delete_reassign_foreign_target,
    acct_member_rename, acct_member_currency, acct_member_delete, acct_owner_delete_shared,
    acct_type_change_shared, acct_create_hidden_name, acct_create_visible_name_ci,
    tx_put_foreign, tx_delete_foreign, tx_bulk_delete_foreign, tx_bulk_recat_foreign,
    tx_delete_hidden_pair, tx_edit_trade_leg, tx_delete_trade_leg, tx_bulk_delete_trade_leg,
    tx_bulk_recat_coupon_leg,
    name_tx_hidden, name_tx_ambiguous, name_transfer_hidden, name_funded_buy_hidden,
    inv_platform_put_foreign, inv_platform_delete_foreign, inv_platform_reassign_foreign_target,
    inv_holding_post_foreign_platform, inv_holding_put_foreign, inv_holding_delete_foreign,
    inv_holding_coupon_foreign_account, inv_event_post_foreign_platform, inv_event_put_foreign,
    inv_event_delete_foreign, inv_funded_buy_foreign_platform, inv_funded_sell_foreign_platform,
    inv_closed_put_foreign, inv_closed_delete_foreign, inv_platform_create, inv_price_override,
    inv_event_edit_after_leave, inv_coupon_shared_merchant,
    imp_shared_name, imp_shared_name_case, imp_two_shared_names, imp_hidden_name, cr02_account, cr02_thread,
    cr02_upload_recheck,
    prop_approve_foreign, prop_reject_foreign, prop_skip_row_foreign, prop_confirm_foreign,
    thread_patch_foreign, thread_delete_foreign, thread_compact_foreign, thread_clear_foreign,
    tool_propose_edit_transaction, tool_propose_delete_transaction, tool_propose_edit_account,
    tool_propose_delete_account, tool_propose_add_balance_adjustment, tool_propose_edit_holding,
    tool_propose_delete_holding, tool_propose_add_holding, tool_propose_add_funded_buy,
    tool_propose_add_funded_sell, tool_propose_add_trades, tool_propose_add_transaction, tool_propose_add_transfer,
    tool_propose_add_account, wr04_funded_tool,
)

MEMBER_CASES: list = _cases(
    member_edit_record, member_delete_record, member_adjust_balance, member_delete_record_c,
    member_last_write_wins, member_delete_twice, member_trade_owner_edit, member_pair_both_writable,
    member_coupon_account_shared, member_funded_buy_shared, member_funded_sell_shared, imp_own,
)

WRITE_CASE_IDS = frozenset(c.id for c in ISOLATION_CASES + MEMBER_CASES)


@pytest.mark.parametrize("case", ISOLATION_CASES, ids=[c.id for c in ISOLATION_CASES])
def test_write_isolation(authed, write_world, monkeypatch, case):
    case.run(authed, write_world, monkeypatch)


@pytest.mark.parametrize("case", MEMBER_CASES, ids=[c.id for c in MEMBER_CASES])
def test_member_can_write(authed, write_world, monkeypatch, case):
    case.run(authed, write_world, monkeypatch)
