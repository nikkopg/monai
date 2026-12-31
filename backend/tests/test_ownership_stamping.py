"""Ownership stamping on create paths (Phase 47).

Each test drives one create path as a second user and checks the owner column holds that
user's id. Synthetic data only; runs against monai_test, never the live database.
"""
import datetime
from decimal import Decimal
import secrets

import pytest
from sqlalchemy import text

from backend.db import engine
from backend.tests.test_mcp import _mcp_session, _tools_call

# Tables whose rows a second user can own, in delete order (children first).
_OWNED = [
    ("price_cache", "owner_user_id"),
    ("proposals", "created_by_user_id"),
    ("closed_positions", "owner_user_id"),
    ("portfolio_value_history", "owner_user_id"),
    ("threads", "user_id"),
    ("accounts", "owner_user_id"),
    ("platforms", "owner_user_id"),
]


def _has_column(c, table: str, column: str) -> bool:
    return bool(
        c.execute(
            text("SELECT 1 FROM information_schema.columns WHERE table_name = :t AND column_name = :c"),
            {"t": table, "c": column},
        ).first()
    )


@pytest.fixture()
def second_user():
    """A second user with a live session; yields (user id, session header)."""
    from backend import users

    with engine.begin() as c:
        uid = c.execute(
            text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
            {"u": f"sam_{secrets.token_hex(3)}"},
        ).scalar_one()
    raw, _ = users.create_session(uid, False)
    yield uid, {"X-Monai-Session": raw}
    with engine.begin() as c:
        if _has_column(c, "accounts", "owner_user_id"):
            c.execute(
                text("DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE owner_user_id = :u)"),
                {"u": uid},
            )
        for table, col in _OWNED:
            if _has_column(c, table, col):
                c.execute(text(f"DELETE FROM {table} WHERE {col} = :u"), {"u": uid})
        c.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})


def test_post_accounts_stamps_acting_user(authed, second_user):
    uid, headers = second_user
    r = authed.post(
        "/accounts",
        json={"name": f"zz47-acct-{secrets.token_hex(3)}", "type": "liquid", "currency": "IDR"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    with engine.connect() as c:
        # to_jsonb keeps a missing column an assertion failure, not an UndefinedColumn error
        owner = c.execute(
            text("SELECT to_jsonb(a) ->> 'owner_user_id' FROM accounts a WHERE id = :i"), {"i": r.json()["id"]}
        ).scalar_one()
    assert owner == str(uid)


def test_mcp_proposal_stamps_admin(client, api_key):
    """A key-only /mcp write has no user in the caller's context; the guard pins it to the admin."""
    from backend import scope

    acct = f"zz47 MCP Wallet {secrets.token_hex(3)}"
    with engine.begin() as c:
        admin = c.execute(text("SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1")).scalar_one()
        c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', 'IDR', :u)"),
            {"n": acct, "u": admin},
        )
    token = scope.CURRENT_USER_ID.set(None)
    try:
        with client:
            hdr = _mcp_session(client, api_key)
            res = _tools_call(client, hdr, "propose_transactions", {"rows": [
                {"date": datetime.date.today().isoformat(), "amount": -45000, "account": acct,
                 "merchant": "zz47 MCP Coffee"}]})
            assert res["isError"] is False, res
            with engine.connect() as c:
                created_by = c.execute(
                    text("SELECT created_by_user_id FROM proposals WHERE channel = 'mcp' "
                         "AND payload::text LIKE '%zz47 MCP Coffee%' ORDER BY created_at DESC LIMIT 1")
                ).scalar_one()
            assert created_by == admin
    finally:
        scope.CURRENT_USER_ID.reset(token)
        with engine.begin() as c:
            c.execute(text("UPDATE proposals SET supersedes_id = NULL WHERE payload::text LIKE '%zz47 MCP Coffee%'"))
            c.execute(text("DELETE FROM proposals WHERE payload::text LIKE '%zz47 MCP Coffee%'"))
            c.execute(text("DELETE FROM accounts WHERE name = :n"), {"n": acct})


# ---------------------------------------------------------------------------
# Task 3: raw-SQL and non-default create paths, plus characterization of the ORM-default paths
# ---------------------------------------------------------------------------

import uuid  # noqa: E402

from backend import scope, users  # noqa: E402
from backend.db import SessionLocal  # noqa: E402


def _as(uid):
    """Put `uid` in context; returns a restore callable."""
    token = scope.CURRENT_USER_ID.set(uid)
    return lambda: scope.CURRENT_USER_ID.reset(token)


def _scalar(sql: str, **params):
    with engine.connect() as c:
        return c.execute(text(sql), params).scalar_one()


def test_manual_price_stamps_acting_user(authed, second_user):
    from backend.models import PriceCache
    from backend.writes import apply_set_price

    uid, headers = second_user
    tick = f"ZZ47{secrets.token_hex(3).upper()}"
    try:
        r = authed.post("/prices/override", json={"ticker": tick, "price": 1234}, headers=headers)
        assert r.status_code == 200, r.text
        owner = _scalar(
            "SELECT owner_user_id FROM price_cache WHERE ticker = :t ORDER BY id DESC LIMIT 1", t=tick
        )
        assert owner == uid
        assert PriceCache.__table__.c.owner_user_id.default is None
        with SessionLocal() as db:  # admin context from conftest; a fetched price stays global
            row = apply_set_price(db, tick, 1200, source="yfinance")
            assert row.owner_user_id is None
            db.rollback()
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM price_cache WHERE ticker = :t"), {"t": tick})
            c.execute(text("DELETE FROM audit_log WHERE entity = 'price_cache' AND after ->> 'ticker' = :t"), {"t": tick})


def test_upload_thread_stamps_acting_user(authed, second_user):
    from backend.tests import doc_fixtures as fx

    uid, headers = second_user
    acct = authed.post(
        "/accounts",
        json={"name": f"zz47-up-{secrets.token_hex(3)}", "type": "liquid", "currency": "IDR"},
        headers=headers,
    ).json()["id"]
    tid = uuid.uuid4()
    try:
        r = authed.post(
            f"/threads/{tid}/attachments",
            files={"file": ("stmt.csv", fx.GENERIC_ID_CSV.encode(), "application/octet-stream")},
            data={"account_id": str(acct)},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert _scalar("SELECT user_id FROM threads WHERE id = :t", t=tid) == uid
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM threads WHERE id = :t"), {"t": tid})


def test_decision_stamps_decider(second_user):
    from backend.models import Proposal
    from backend.proposals import transition
    from backend.tools import _make_proposal

    uid, _ = second_user
    with SessionLocal() as db:
        try:
            made = {}
            for status in ("confirmed", "rejected", "expired", "superseded"):
                pid, _tok = _make_proposal("add_transaction", {"operation": "add_transaction", "rows": []},
                                           channel="chat", db=db)
                made[status] = db.get(Proposal, uuid.UUID(pid))
            restore = _as(uid)
            try:
                for status, p in made.items():
                    transition(p, status)
            finally:
                restore()
            assert made["confirmed"].decided_by_user_id == uid
            assert made["rejected"].decided_by_user_id == uid
            assert made["expired"].decided_by_user_id is None
            assert made["superseded"].decided_by_user_id is None
        finally:
            db.rollback()


@pytest.mark.parametrize("path", ["account_delete", "category_delete", "category_merge"])
def test_bulk_reassign_stamps_updated_by(second_user, path):
    from backend import writes
    from backend.models import Account, Category, Transaction

    uid, _ = second_user
    tag = secrets.token_hex(3)
    with SessionLocal() as db:
        try:
            # Owned by the acting user: a delete is owner-only since Phase 49.
            acct = Account(name=f"zz47 bulk {tag}", type="liquid", currency="IDR", owner_user_id=uid)
            other = Account(name=f"zz47 bulk2 {tag}", type="liquid", currency="IDR", owner_user_id=uid)
            c_from = Category(name=f"zz47 from {tag}", kind="expense", is_system=False)
            c_into = Category(name=f"zz47 into {tag}", kind="expense", is_system=False)
            db.add_all([acct, other, c_from, c_into])
            db.flush()
            tx = Transaction(date=datetime.datetime(2026, 1, 5), amount=-1000, currency="IDR",
                             account_id=acct.id, category_id=c_from.id)
            db.add(tx)
            db.flush()
            assert tx.updated_by_user_id is None
            # Merge is admin-only (D-20); the other two paths act as the second user.
            actor = users.admin_user_id() if path == "category_merge" else uid
            restore = _as(actor)
            try:
                if path == "account_delete":
                    writes.apply_delete_account(db, acct.id, None, reassign_to=other.id)
                elif path == "category_delete":
                    writes.apply_delete_category(db, c_from.id, None, reassign_to=c_into.id)
                else:
                    writes.apply_merge_category(db, c_from.name, c_into.name)
            finally:
                restore()
            db.flush()
            got = db.execute(text("SELECT updated_by_user_id FROM transactions WHERE id = :i"), {"i": tx.id}).scalar_one()
            assert got == actor
        finally:
            db.rollback()


def test_post_platform_stamps_acting_user(authed, second_user):
    uid, headers = second_user
    r = authed.post("/platforms", json={"name": f"zz47 plat {secrets.token_hex(3)}", "kind": "test"}, headers=headers)
    assert r.status_code == 201, r.text
    assert _scalar("SELECT owner_user_id FROM platforms WHERE id = :i", i=r.json()["id"]) == uid


def test_import_new_account_stamps_acting_user(authed, second_user):
    uid, headers = second_user
    name = f"zz47 imp {secrets.token_hex(3)}"
    body = ("account;category;currency;amount;type;note;date;transfer\n"
            f"{name};Food;IDR;-12000;Expenses;zz47;2024-02-01 10:00:00;false\n")
    r = authed.post("/import", files={"file": ("zz47.csv", body.encode(), "text/csv")}, headers=headers)
    assert r.status_code == 200, r.text
    assert _scalar("SELECT owner_user_id FROM accounts WHERE name = :n", n=name) == uid


def test_transaction_add_and_edit_stamp_actors(authed, second_user):
    uid, headers = second_user
    name = f"zz47 tx {secrets.token_hex(3)}"
    r = authed.post("/transactions", json={"date": "2026-01-05T12:00:00", "amount": -5000, "account": name},
                    headers=headers)
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    q = "SELECT created_by_user_id, updated_by_user_id FROM transactions WHERE id = :i"
    with engine.connect() as c:
        assert tuple(c.execute(text(q), {"i": tid}).one()) == (uid, None)
    r = authed.put(f"/transactions/{tid}", json={"notes": "zz47 edit"}, headers=headers)
    assert r.status_code == 200, r.text
    with engine.connect() as c:
        assert tuple(c.execute(text(q), {"i": tid}).one()) == (uid, uid)


def test_new_transfer_is_not_marked_edited(second_user):
    """WR-01 / D-12: setting the pair id after flush must not stamp updated_by at creation."""
    from backend.writes import apply_add_transaction, apply_add_transfer

    uid, _ = second_user
    a, b = (f"zz47 xfer {secrets.token_hex(3)}" for _ in range(2))
    restore = _as(uid)
    db = SessionLocal()
    try:
        for name in (a, b):  # auto-create both IDR accounts
            apply_add_transaction(db, {"date": "2026-01-05T12:00:00", "amount": "1000", "account": name})
        leg_a, leg_b = apply_add_transfer(
            db,
            {"date": "2026-01-06T12:00:00", "amount": "-500", "account": a},
            {"date": "2026-01-06T12:00:00", "amount": "500", "account": b},
        )
        db.commit()
        ids = [leg_a.id, leg_b.id]
    finally:
        db.close()
        restore()
    with engine.connect() as c:
        rows = c.execute(text("SELECT transfer_pair_id, created_by_user_id, updated_by_user_id "
                              "FROM transactions WHERE id = ANY(:i) ORDER BY id"), {"i": ids}).all()
    assert [tuple(r) for r in rows] == [(ids[0], uid, None), (ids[0], uid, None)]


def test_chat_thread_stamps_acting_user(second_user):
    from backend import chat_service

    uid, _ = second_user
    tid = uuid.uuid4()
    restore = _as(uid)
    try:
        chat_service._begin_turn(tid, True, "zz47 question")
    finally:
        restore()
    assert _scalar("SELECT user_id FROM threads WHERE id = :t", t=tid) == uid


def test_account_add_audit_row_carries_acting_user(authed, second_user):
    uid, headers = second_user
    r = authed.post("/accounts", json={"name": f"zz47 aud {secrets.token_hex(3)}", "type": "liquid",
                                       "currency": "IDR"}, headers=headers)
    assert r.status_code == 201, r.text
    got = _scalar("SELECT user_id FROM audit_log WHERE entity = 'account' AND entity_id = :i AND operation = 'add'",
                  i=r.json()["id"])
    assert got == uid


# --- System jobs stamp the parent's owner, never the context (D-16, D-16a) ---------------------


def _owned_platform(db, uid) -> int:
    """A platform owned by `uid` while the autouse admin stays in context."""
    from backend.models import Platform

    p = Platform(name=f"zz47-plat-{secrets.token_hex(3)}", kind="exchange", owner_user_id=uid)
    db.add(p)
    db.commit()
    return p.id


def _purge_job_rows(db, tickers, plat_ids) -> None:
    """Remove what a job test created, before second_user's teardown deletes the platform."""
    db.rollback()
    for t in tickers:
        for sql in (
            "DELETE FROM audit_log WHERE before->>'ticker' = :t OR after->>'ticker' = :t",
            "DELETE FROM proposals WHERE payload->>'key' LIKE '%' || :t || '%'",
            "DELETE FROM portfolio_value_history WHERE ticker = :t",
            "DELETE FROM closed_positions WHERE ticker = :t",
            "DELETE FROM portfolio_events WHERE ticker = :t",
            "DELETE FROM holdings WHERE ticker = :t",
            "DELETE FROM price_cache WHERE ticker = :t",
        ):
            db.execute(text(sql), {"t": t})
    for p in plat_ids:
        db.execute(text("DELETE FROM platforms WHERE id = :p"), {"p": p})
    db.commit()


@pytest.fixture()
def job_db(second_user):
    from backend.db import SessionLocal

    s = SessionLocal()
    made = {"tickers": [], "plats": []}
    try:
        yield s, made
    finally:
        _purge_job_rows(s, made["tickers"], made["plats"])
        s.close()


def _priced_holding_on_foreign_platform(db, made, uid) -> tuple[str, int]:
    from backend.models import Holding, PriceCache

    ticker = f"ZZ47{secrets.token_hex(3).upper()}"
    plat = _owned_platform(db, uid)
    made["tickers"].append(ticker)
    made["plats"].append(plat)
    db.add(Holding(ticker=ticker, quantity=Decimal("3"), avg_cost=Decimal("100"), currency="IDR",
                   asset_type="other", platform_id=plat))
    db.add(PriceCache(ticker=ticker, price=Decimal("150"), currency="IDR", source="fetched",
                      fetched_at=datetime.datetime.now(datetime.timezone.utc)))
    db.commit()
    return ticker, plat


def _history_owner(ticker, plat):
    return _scalar("SELECT owner_user_id FROM portfolio_value_history WHERE ticker = :t AND platform_id = :p",
                   t=ticker, p=plat)


def test_snapshot_stamps_platform_owner(second_user, job_db):
    from backend.portfolio import snapshot_all_holdings

    uid, _ = second_user
    db, made = job_db
    ticker, plat = _priced_holding_on_foreign_platform(db, made, uid)
    restore = _as(uid)  # the job runs once per user; the owner's run writes the owner's row
    try:
        snapshot_all_holdings(db)
        db.commit()
    finally:
        restore()
    assert _history_owner(ticker, plat) == uid


def test_snapshot_fails_closed_with_no_user_in_context(second_user, job_db):
    from backend.portfolio import snapshot_all_holdings

    uid, _ = second_user
    db, made = job_db
    _priced_holding_on_foreign_platform(db, made, uid)
    restore = _as(None)
    try:
        with pytest.raises(RuntimeError):
            snapshot_all_holdings(db)
    finally:
        restore()


def test_bond_job_proposals_carry_platform_owner(second_user, job_db):
    from backend import bonds
    from backend.models import Account, Holding

    uid, _ = second_user
    db, made = job_db
    today = datetime.date.today()
    ticker = f"ZZ47{secrets.token_hex(3).upper()}"
    plat = _owned_platform(db, uid)
    made["tickers"].append(ticker)
    made["plats"].append(plat)
    acct = Account(name=f"zz47-coupon-{secrets.token_hex(3)}", type="liquid", currency="IDR", owner_user_id=uid)
    db.add(acct)
    db.flush()
    db.add(Holding(ticker=ticker, quantity=Decimal("12000000"), avg_cost=Decimal("1"), currency="IDR",
                   asset_type="bond", platform_id=plat, purchase_date=today - datetime.timedelta(days=20),
                   coupon_rate=Decimal("6"), coupon_floating=False, coupon_day=min(today.day, 28),
                   maturity_date=today, coupon_tax_pct=Decimal("10"), coupon_account_id=acct.id))
    db.commit()
    restore = _as(uid)  # the job runs once per owner
    try:
        bonds.propose_due(db, today)
        db.commit()
        rows = db.execute(
            text("SELECT operation, created_by_user_id FROM proposals WHERE payload->>'key' LIKE '%' || :t || '%'"),
            {"t": ticker},
        ).all()
    finally:
        restore()
        db.execute(text("DELETE FROM transactions WHERE account_id = :a"), {"a": acct.id})
        db.execute(text("DELETE FROM accounts WHERE id = :a"), {"a": acct.id})
        db.commit()
    assert {op for op, _ in rows} == {"add_coupon", "add_funded_sell"}
    assert {owner for _, owner in rows} == {uid}


def test_close_position_if_flat_owner_from_platform(second_user, job_db):
    from backend.writes import apply_add_portfolio_event, close_position_if_flat

    uid, _ = second_user
    db, made = job_db
    ticker = f"ZZ47{secrets.token_hex(3).upper()}"
    plat = _owned_platform(db, uid)
    made["tickers"].append(ticker)
    made["plats"].append(plat)
    restore = _as(uid)  # the events go in as the platform's owner (49-04: a platform id is the caller's own)
    try:
        for etype, price in (("buy", 100), ("sell", 120)):
            apply_add_portfolio_event(db, {
                "ticker": ticker, "event_type": etype, "quantity": 2, "price": price,
                "platform_id": plat, "currency": "IDR", "date": "2026-01-05", "asset_type": "other",
            })
        db.commit()
    finally:
        restore()
    restore = _as(None)  # the hand-run close script has no user
    try:
        rec = close_position_if_flat(db, ticker, plat)
        db.commit()
    finally:
        restore()
    assert rec is not None and rec.owner_user_id == uid
    audit_user = _scalar(
        "SELECT user_id FROM audit_log WHERE entity = 'closed_position' AND entity_id = :i", i=rec.id
    )
    assert audit_user is None


def test_missing_context_fails_closed(job_db):
    from backend.models import Account, Thread
    from backend.tools import _make_proposal

    db, _ = job_db
    restore = _as(None)
    try:
        for make in (
            lambda: db.add(Account(name=f"zz47-nouser-{secrets.token_hex(3)}", type="liquid", currency="IDR")),
            lambda: db.add(Thread(title="zz47 no user")),
            lambda: _make_proposal("add_transaction", {}, "chat", db=db),
        ):
            with pytest.raises(Exception) as ei:
                make()
                db.flush()
            assert "no user in context" in str(ei.value)
            db.rollback()
    finally:
        restore()
    assert _scalar("SELECT count(*) FROM accounts WHERE name LIKE 'zz47-nouser-%'") == 0
    assert _scalar("SELECT count(*) FROM threads WHERE title = 'zz47 no user'") == 0
