"""Setup state on the users row (Phase 52, ONB-04): GET /auth/me and PUT /me/onboarding.
Opening balances on POST /accounts (ONB-01) and the rows a walkthrough leaves (ONB-05).

All values are synthetic.
"""
import secrets
from decimal import Decimal

import pytest
from sqlalchemy import text

from backend import main, users
from backend.db import engine
from backend.tests.leak_fixture import purge

NEW = {"step": None, "skipped": [], "deferred": False, "done": False}


@pytest.fixture()
def make_user():
    """A fresh user with a live session: (id, headers)."""
    ids: list[int] = []

    def _make():
        with engine.begin() as c:
            uid = c.execute(
                text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
                {"u": f"zz52_{secrets.token_hex(4)}"},
            ).scalar_one()
        ids.append(uid)
        token, _ = users.create_session(uid, False)
        return uid, {"X-Monai-Session": token}

    yield _make
    purge(ids)  # also drops the accounts, platforms and holdings a test gave them


def _setup(client, headers) -> dict:
    r = client.get("/auth/me", headers=headers)
    assert r.status_code == 200, r.text
    return r.json().get("setup")


def _put(client, headers, body: dict) -> dict:
    r = client.put("/me/onboarding", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["setup"]


def test_new_user_starts_with_open_setup(authed, make_user):
    _, h = make_user()
    assert _setup(authed, h) == NEW


def test_putting_setup_off_is_stored(authed, make_user):
    _, h = make_user()
    r = authed.put("/me/onboarding", json={"deferred": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"setup": {**NEW, "deferred": True}}
    assert _setup(authed, h) == {**NEW, "deferred": True}


def _row(uid: int) -> tuple:
    with engine.connect() as c:
        return tuple(c.execute(
            text("SELECT onboarding_state::text, onboarded_at, preferences::text FROM users WHERE id = :i"),
            {"i": uid}).one())


@pytest.mark.parametrize("body", [
    {"step": 0}, {"step": 4}, {"step": "1"}, {"skipped": [4]}, {"done": False},
    {"onboarded_at": "2000-01-01T00:00:00Z"}, {"user_id": 1}, {"hide_amounts": True},
], ids=repr)
def test_anything_outside_the_allowlist_is_refused_and_not_stored(authed, make_user, body):
    uid, h = make_user()
    before = _row(uid)
    assert authed.put("/me/onboarding", json=body, headers=h).status_code == 422
    assert _row(uid) == before


def test_partial_saves_merge_and_skipped_is_sorted_without_repeats(authed, make_user):
    _, h = make_user()
    assert _put(authed, h, {}) == NEW
    assert _put(authed, h, {"skipped": [3, 1, 3]})["skipped"] == [1, 3]
    _put(authed, h, {"deferred": True})
    want = {"step": 2, "skipped": [1, 3], "deferred": True, "done": False}
    assert _put(authed, h, {"step": 2}) == want
    assert _put(authed, h, {}) == want
    assert _setup(authed, h) == want


def test_done_is_stamped_once_and_never_turns_back(authed, make_user):
    uid, h = make_user()
    assert _put(authed, h, {"done": True})["done"] is True
    first = _row(uid)[1]
    assert first is not None
    assert _put(authed, h, {"done": True})["done"] is True
    assert _put(authed, h, {"step": 1, "deferred": False})["done"] is True
    assert _row(uid)[1] == first


def test_a_second_session_reads_what_the_first_saved(authed, make_user):
    uid, first = make_user()
    token, _ = users.create_session(uid, False)
    second = {"X-Monai-Session": token}
    _put(authed, first, {"step": 2, "skipped": [1]})
    assert _setup(authed, second) == _setup(authed, first) == {**NEW, "step": 2, "skipped": [1]}
    _put(authed, second, {"step": 3})  # two devices: the last write wins
    assert _setup(authed, first)["step"] == 3


def test_one_users_saves_leave_the_other_row_untouched(authed, make_user):
    _, a = make_user()
    b_id, b = make_user()
    _put(authed, b, {"step": 2, "skipped": [1]})
    before = _row(b_id)
    for body in ({"step": 3, "skipped": [1, 2], "deferred": True}, {"done": True}):
        _put(authed, a, body)
    assert _row(b_id) == before
    assert _setup(authed, b) == {**NEW, "step": 2, "skipped": [1]}


def test_setup_and_preferences_do_not_touch_each_other(authed, make_user):
    uid, h = make_user()
    prefs = _row(uid)[2]
    _put(authed, h, {"step": 2, "deferred": True})
    assert _row(uid)[2] == prefs
    state = _row(uid)[:2]
    assert authed.put("/me/preferences", json={"hide_amounts": True}, headers=h).status_code == 200
    assert _row(uid)[:2] == state


OWNED = {
    "accounts": "SELECT count(*) FROM accounts WHERE owner_user_id = :u",
    "transactions": "SELECT count(*) FROM transactions t JOIN accounts a ON a.id = t.account_id "
                    "WHERE a.owner_user_id = :u",
    "platforms": "SELECT count(*) FROM platforms WHERE owner_user_id = :u",
    "holdings": "SELECT count(*) FROM holdings h JOIN platforms p ON p.id = h.platform_id WHERE p.owner_user_id = :u",
    "portfolio_events": "SELECT count(*) FROM portfolio_events e JOIN platforms p ON p.id = e.platform_id "
                        "WHERE p.owner_user_id = :u",
    "audit_log": "SELECT count(*) FROM audit_log WHERE user_id = :u",
    "proposals": "SELECT count(*) FROM proposals WHERE created_by_user_id = :u OR decided_by_user_id = :u",
}


def test_a_skipped_walkthrough_writes_no_ledger_rows(authed, make_user):
    steps_id, steps = make_user()
    whole_id, whole = make_user()
    for body in ({"step": 1}, {"skipped": [1], "step": 2}, {"skipped": [1, 2], "step": 3}, {"done": True}):
        _put(authed, steps, body)
    _put(authed, whole, {"deferred": True})
    with engine.connect() as c:
        for uid in (steps_id, whole_id):
            assert {k: c.execute(text(q), {"u": uid}).scalar_one() for k, q in OWNED.items()} == dict.fromkeys(OWNED, 0)


def _count(uid: int, what: str) -> int:
    with engine.connect() as c:
        return c.execute(text(OWNED[what]), {"u": uid}).scalar_one()


def _add_account(client, headers, **extra):
    body = {"name": "Savings", "type": "liquid", "currency": "IDR", **extra}
    return client.post("/accounts", json=body, headers=headers)


def _rows(account_id: int) -> list[tuple]:
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(
            "SELECT amount, currency, category, is_transfer, date::date = CURRENT_DATE "
            "FROM transactions WHERE account_id = :a ORDER BY id"), {"a": account_id})]


def _income(client, headers) -> float:
    r = client.get("/cashflow/summary", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["totals"]["income"]


@pytest.mark.parametrize("currency,balance", [("IDR", 1500000), ("USD", 250.75), ("IDR", -400000)])
def test_opening_balance_is_one_adjustment_dated_today_and_not_income(authed, make_user, currency, balance):
    _, h = make_user()
    income = _income(authed, h)
    r = _add_account(authed, h, currency=currency, opening_balance=balance)
    assert r.status_code == 201, r.text
    acc = r.json()["id"]
    assert _rows(acc) == [(Decimal(str(balance)), currency, "Adjustment", True, True)]
    assert _income(authed, h) == income
    liquid = authed.get("/net-worth", headers=h).json()["liquid_accounts"]
    assert [a["native_balance"] for a in liquid if a["id"] == acc] == [balance]


@pytest.mark.parametrize("extra", [{}, {"opening_balance": None}, {"opening_balance": 0}], ids=repr)
def test_no_opening_balance_writes_no_row(authed, make_user, extra):
    uid, h = make_user()
    r = _add_account(authed, h, **extra)
    assert r.status_code == 201, r.text
    assert (_count(uid, "accounts"), _count(uid, "transactions")) == (1, 0)


def test_a_taken_name_adds_neither_account_nor_row(authed, make_user):
    uid, h = make_user()
    assert _add_account(authed, h, opening_balance=500000).status_code == 201
    r = _add_account(authed, h, opening_balance=750000)
    assert (r.status_code, r.json()["detail"]) == (422, "An account named 'Savings' already exists")
    assert (_count(uid, "accounts"), _count(uid, "transactions")) == (1, 1)


def test_a_failed_opening_balance_leaves_no_account(authed, make_user, monkeypatch):
    uid, h = make_user()

    def refuse(*_args, **_kwargs):
        raise ValueError("synthetic failure")

    monkeypatch.setattr(main, "apply_add_balance_adjustment", refuse)
    r = _add_account(authed, h, opening_balance=500000)
    assert (r.status_code, r.json().get("detail")) == (422, "synthetic failure")
    assert (_count(uid, "accounts"), _count(uid, "transactions"), _count(uid, "audit_log")) == (0, 0, 0)


def test_a_walkthrough_leaves_only_what_was_entered(authed, make_user):
    uid, h = make_user()
    assert _add_account(authed, h, opening_balance=500000).status_code == 201
    plat = authed.post("/platforms", json={"name": "Broker A", "currency": "IDR"}, headers=h)
    assert plat.status_code == 201, plat.text
    holding = authed.post("/holdings", headers=h, json={
        "ticker": "ABC", "platform_id": plat.json()["id"], "quantity": 10, "avg_cost": 8000,
        "asset_type": "idx_stock", "currency": "IDR"})
    assert holding.status_code == 201, holding.text
    assert _put(authed, h, {"done": True})["done"] is True
    owned = ("accounts", "transactions", "platforms", "holdings", "portfolio_events", "proposals")
    assert {k: _count(uid, k) for k in owned} == {
        "accounts": 1, "transactions": 1, "platforms": 1, "holdings": 1, "portfolio_events": 0, "proposals": 0}
    with engine.connect() as c:
        assert c.execute(text("SELECT category FROM transactions t JOIN accounts a ON a.id = t.account_id "
                              "WHERE a.owner_user_id = :u"), {"u": uid}).scalar_one() == "Adjustment"


def test_one_dollar_holding_leaves_one_holding_and_its_opening_event(authed, make_user, monkeypatch):
    monkeypatch.setattr("backend.fx.get_rate",
                        lambda base, quote, as_of, db: Decimal("1") if base == quote else Decimal("10000"))
    uid, h = make_user()
    plat = authed.post("/platforms", json={"name": "Broker A", "currency": "USD"}, headers=h)
    assert plat.status_code == 201, plat.text
    holding = authed.post("/holdings", headers=h, json={
        "ticker": "ABC", "platform_id": plat.json()["id"], "quantity": 10, "avg_cost": 5,
        "asset_type": "other", "currency": "USD"})
    assert holding.status_code == 201, holding.text
    owned = ("accounts", "transactions", "holdings", "portfolio_events")
    assert {k: _count(uid, k) for k in owned} == {
        "accounts": 0, "transactions": 0, "holdings": 1, "portfolio_events": 1}


def _add_platform(client, headers, name="Broker A"):
    return client.post("/platforms", json={"name": name, "currency": "IDR"}, headers=headers)


def test_a_repeated_platform_name_is_a_sentence_and_changes_nothing(authed, make_user):
    uid, h = make_user()
    _, other = make_user()
    taken = "A platform named 'Broker A' already exists"
    assert _add_platform(authed, h).status_code == 201
    r = _add_platform(authed, h)
    assert (r.status_code, r.json().get("detail")) == (422, taken)

    second = _add_platform(authed, h, "Broker B")  # the next request works
    assert second.status_code == 201, second.text
    pid = second.json()["id"]
    r = authed.put(f"/platforms/{pid}", json={"name": "Broker A"}, headers=h)
    assert (r.status_code, r.json().get("detail")) == (422, taken)
    names = [p["name"] for p in authed.get("/platforms", headers=h).json()]
    assert names == ["Broker A", "Broker B"]
    assert (_count(uid, "platforms"), _count(uid, "audit_log")) == (2, 2)
    assert authed.put(f"/platforms/{pid}", json={"name": "Broker C"}, headers=h).status_code == 200

    assert _add_platform(authed, other).status_code == 201  # the name is per owner


def test_replacing_a_leftover_row_touches_no_other_platform(authed, make_user):
    _, a = make_user()
    _, b = make_user()
    mine = _add_platform(authed, a).json()["id"]
    second = _add_platform(authed, a, "Broker B").json()["id"]
    theirs = _add_platform(authed, b).json()["id"]

    def add(headers, platform_id, quantity):
        r = authed.post("/holdings", headers=headers, json={
            "ticker": "ABC", "platform_id": platform_id, "quantity": quantity, "avg_cost": 8000, "currency": "IDR"})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def ids(platform_id):
        with engine.connect() as c:
            return c.execute(text("SELECT id FROM holdings WHERE platform_id = :p"), {"p": platform_id}).scalars().all()

    add(a, mine, 0)
    kept, foreign = add(a, second, 0), add(b, theirs, 0)
    new = add(a, mine, 5)
    assert (ids(mine), ids(second), ids(theirs)) == ([new], [kept], [foreign])
