"""
Phase 48: the scope helpers, one visibility predicate per owned root (D-04, D-12a, D-17).

Runs on the four-user leak_world (synthetic rows, monai_test): the visible-account set in
SQL and ORM form, the owned-platform set, the id loaders that cannot tell a missing id from
a foreign one, and the fail-closed no-user behaviour.
"""

import uuid

import pytest
from sqlalchemy import select, text

from backend import scope
from backend.db import SessionLocal, engine
from backend.models import Account
from backend.tests.leak_fixture import leak_world  # noqa: F401  (fixture)


@pytest.fixture()
def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def _ids(sql: str, **params) -> list:
    with engine.connect() as c:
        return sorted(c.execute(text(sql), params).scalars())


# ---------------------------------------------------------------------------
# Visible and owned sets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("v", ["A", "B", "C", "D"])
def test_visible_set_sql_orm_and_fixture_agree(leak_world, db, v):  # noqa: F811
    w = leak_world
    with scope.as_user(w.uid[v]):
        orm = sorted(db.scalars(select(Account.id).where(Account.id.in_(scope.visible_account_ids()))))
        raw = _ids(f"SELECT id FROM accounts WHERE id IN {scope.VISIBLE_ACCOUNT_IDS}", **scope.uid_params())
    assert orm == raw == w.visible_account_ids(v)


def test_shared_account_is_one_row_for_each_member(leak_world):  # noqa: F811
    w = leak_world
    shared = w.accts["shared"].id
    for v in ("A", "B", "C"):
        with scope.as_user(w.uid[v]):
            n = _ids(f"SELECT id FROM accounts WHERE id IN {scope.VISIBLE_ACCOUNT_IDS} AND id = :s",
                     **scope.uid_params({"s": shared}))
            with engine.connect() as c:
                count = c.execute(
                    text(f"SELECT COUNT(*) FROM accounts a WHERE a.id IN {scope.VISIBLE_ACCOUNT_IDS}"),
                    scope.uid_params(),
                ).scalar_one()
        assert n == [shared]
        assert count == len(w.visible_account_ids(v)), f"viewer {v}: fan-out"


def test_only_the_shared_account_is_visible_to_c_and_none_to_d(leak_world):  # noqa: F811
    w = leak_world
    assert w.visible_account_ids("C") == [w.accts["shared"].id]
    assert w.visible_account_ids("D") == []


@pytest.mark.parametrize("v", ["A", "B", "D"])
def test_owned_platforms(leak_world, db, v):  # noqa: F811
    w = leak_world
    with scope.as_user(w.uid[v]):
        orm = sorted(db.scalars(scope.owned_platform_ids()))
        raw = _ids(f"SELECT id FROM platforms WHERE id IN {scope.OWNED_PLATFORM_IDS}", **scope.uid_params())
    assert orm == raw == sorted(w.owned_platform_ids(v))


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


def _holding_id(w, v: str) -> int:
    return _ids("SELECT id FROM holdings WHERE platform_id = :p", p=w.platform_id[v])[0]


def _attachment_id(w, v: str):
    return _ids("SELECT id FROM attachments WHERE thread_id = :t", t=w.thread[v][0])[0]


def _roots(w, v: str) -> dict:
    """label -> (loader, id of v's own row)."""
    return {
        "account": (scope.require_account, w.accts[f"{v}_priv"].id),
        "platform": (scope.require_platform, w.platform_id[v]),
        "holding": (scope.require_holding, _holding_id(w, v)),
        "closed_position": (scope.require_closed_position, w.closed[v][0]),
        "thread": (scope.require_thread, w.thread[v][0]),
        "attachment": (scope.require_attachment, _attachment_id(w, v)),
        "proposal": (scope.require_proposal, w.proposal[v][0]),
    }


_MISSING = {
    "account": 2_000_000_000, "platform": 2_000_000_000, "holding": 2_000_000_000,
    "closed_position": 2_000_000_000,
    "thread": uuid.UUID(int=0), "attachment": uuid.UUID(int=0), "proposal": uuid.UUID(int=0),
}


@pytest.mark.parametrize("label", list(_MISSING))
def test_loader_returns_own_row_and_cannot_tell_foreign_from_missing(leak_world, db, label):  # noqa: F811
    w = leak_world
    mine, theirs = _roots(w, "B")[label], _roots(w, "A")[label]
    with scope.as_user(w.uid["B"]):
        row = mine[0](db, mine[1])
        assert row.id == mine[1]
        with pytest.raises(scope.NotFound) as foreign:
            theirs[0](db, theirs[1])
        with pytest.raises(scope.NotFound) as missing:
            mine[0](db, _MISSING[label])
    assert isinstance(foreign.value, LookupError)
    assert str(foreign.value).replace(str(theirs[1]), "<id>") == str(missing.value).replace(
        str(_MISSING[label]), "<id>")


def test_account_loader_admits_a_member_of_the_shared_account(leak_world, db):  # noqa: F811
    w = leak_world
    for v in ("A", "B", "C"):
        with scope.as_user(w.uid[v]):
            assert scope.require_account(db, w.accts["shared"].id).id == w.accts["shared"].id
    with scope.as_user(w.uid["D"]), pytest.raises(scope.NotFound):
        scope.require_account(db, w.accts["shared"].id)


# ---------------------------------------------------------------------------
# No user, as_user
# ---------------------------------------------------------------------------


def test_nothing_runs_without_a_user(db):
    token = scope.CURRENT_USER_ID.set(None)
    try:
        calls = [scope.uid_params, scope.visible_account_ids, scope.owned_platform_ids]
        calls += [lambda f=f: f(db, 1) for f in (
            scope.require_account, scope.require_platform, scope.require_holding, scope.require_closed_position)]
        calls += [lambda f=f: f(db, uuid.UUID(int=0)) for f in (
            scope.require_thread, scope.require_attachment, scope.require_proposal)]
        for call in calls:
            with pytest.raises(RuntimeError, match="no user in context"):
                call()
    finally:
        scope.CURRENT_USER_ID.reset(token)


def test_as_user_restores_the_previous_value_after_a_raise():
    token = scope.CURRENT_USER_ID.set(7)
    try:
        with pytest.raises(ValueError):
            with scope.as_user(9):
                assert scope.current_user_id() == 9
                raise ValueError("boom")
        assert scope.current_user_id() == 7
    finally:
        scope.CURRENT_USER_ID.reset(token)



# ---------------------------------------------------------------------------
# Names the model or an import passes resolve inside the visible set only (D-16)
# ---------------------------------------------------------------------------


def _ref_as(w, v: str, name: str):
    from backend import tools

    with scope.as_user(w.uid[v]):
        return tools._account_ref(name)


def test_account_ref_never_reaches_a_foreign_account(leak_world):  # noqa: F811
    w = leak_world
    a_priv, b_priv, shared = w.accts["A_priv"], w.accts["B_priv"], w.accts["shared"]
    nowhere = f"zz48 nowhere {uuid.uuid4().hex[:8]}"
    # B cannot see A's private account: same answer as a name that exists nowhere.
    assert _ref_as(w, "B", nowhere) is None
    assert _ref_as(w, "B", a_priv.name) is None
    assert _ref_as(w, "B", b_priv.name) == (b_priv.name, "IDR")
    # A sees one account called that.
    assert _ref_as(w, "A", shared.name) == (shared.name, "IDR")


def test_account_ref_refuses_a_name_matching_two_visible_accounts(leak_world):  # noqa: F811
    w = leak_world
    # B owns B_clash and is a member of the shared account, both named alike.
    assert w.accts["B_clash"].name == w.accts["shared"].name
    with pytest.raises(ValueError, match="more than one of your accounts"):
        _ref_as(w, "B", w.accts["shared"].name)


def test_importer_lookup_stays_inside_the_visible_set(leak_world, db):  # noqa: F811
    from backend import importer

    w = leak_world
    a_priv, b_priv, shared = w.accts["A_priv"], w.accts["B_priv"], w.accts["shared"]
    try:
        with scope.as_user(w.uid["B"]):
            # A's private name is unknown to B: B gets a new account of their own.
            made = importer._get_or_create_account(db, a_priv.name)
            assert made.id != a_priv.id and made.owner_user_id == w.uid["B"]
            assert importer._get_or_create_account(db, b_priv.name).id == b_priv.id
            with pytest.raises(ValueError, match="more than one of your accounts"):
                importer._get_or_create_account(db, shared.name)
    finally:
        db.rollback()


def test_find_accounts_and_platforms_list_the_visible_rows_only(leak_world):  # noqa: F811
    from backend import tools

    w = leak_world
    with scope.as_user(w.uid["B"]):
        accts = {r["id"] for r in tools.find_accounts(name="zz48", limit=50)["rows"]}
        plats = {r["id"] for r in tools.find_platforms(name="zz48", limit=50)["rows"]}
    assert accts == set(w.visible_account_ids("B"))
    assert plats == set(w.owned_platform_ids("B"))


# ---------------------------------------------------------------------------
# MCP capture reads: history suggestions, duplicate flags, account refs (D-16a)
# ---------------------------------------------------------------------------


def _merchant_keys(w, accts) -> set:
    from backend.mcp_writes import _merchant_key

    return {k for t in w.txs if t.acct in accts if (k := _merchant_key(t.merchant))}


def test_history_categories_reads_only_my_ledger(leak_world, db):  # noqa: F811
    from backend.mcp_writes import _history_categories

    w = leak_world
    a_keys = _merchant_keys(w, {"A_priv", "A_same"})
    b_keys = _merchant_keys(w, {"B_priv", "B_same", "B_clash", "shared"})
    assert a_keys and not a_keys & b_keys
    with scope.as_user(w.uid["B"]):
        seen_by_b = set(_history_categories(db, "IDR"))
    with scope.as_user(w.uid["A"]):
        seen_by_a = set(_history_categories(db, "IDR"))
    assert not a_keys & seen_by_b, f"B is suggested categories from A's merchants: {sorted(a_keys & seen_by_b)}"
    assert a_keys <= seen_by_a
    assert b_keys & seen_by_b


def _capture(db, uid: int, account: str, amount, day) -> "uuid.UUID":
    """A pending add_transaction proposal created by `uid` (removed by the caller)."""
    import datetime as dt

    from backend.models import Proposal

    row = {"before": None, "after": {"date": str(day), "amount": str(amount), "account": account,
                                     "category": None, "merchant": "zz48 probe", "notes": None,
                                     "currency": "IDR", "is_transfer": False}}
    with scope.as_user(uid):
        p = Proposal(token=f"zz48dup{uuid.uuid4().hex[:20]}", operation="add_transaction", status="pending",
                     payload={"operation": "add_transaction", "rows": [row]},
                     expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1), channel="chat")
        db.add(p)
        db.commit()
    return p


def _flags_as(db, uid: int, *proposals):
    from backend.mcp_writes import duplicate_flags

    db.expire_all()
    with scope.as_user(uid):
        return duplicate_flags(db, list(proposals))


def test_duplicate_flags_ignore_other_users(leak_world, db):  # noqa: F811
    from backend.models import Proposal

    w = leak_world
    a_rent = next(t for t in w.txs if t.acct == "A_priv")
    b_rent = next(t for t in w.txs if t.acct == "B_priv")
    clash = next(t for t in w.txs if t.acct == "B_clash")
    shared_name = w.accts["shared"].name
    made = []
    try:
        # B names A's private account and A's exact amount and day: B cannot see that account.
        foreign = _capture(db, w.uid["B"], w.accts["A_priv"].name, a_rent.amount, a_rent.date.date())
        own = _capture(db, w.uid["B"], w.accts["B_priv"].name, b_rent.amount, b_rent.date.date())
        # The shared name matches two accounts B can see: no flag rather than a guessed one.
        ambiguous = _capture(db, w.uid["B"], shared_name, clash.amount, clash.date.date())
        made += [foreign, own, ambiguous]
        out = _flags_as(db, w.uid["B"], foreign, own, ambiguous)
        assert out[foreign.id] == [[]]
        assert [f["id"] for f in out[own.id][0]] == [b_rent.id]
        assert out[ambiguous.id] == [[]]

        # A pending proposal of A on the shared account is no match target for C's identical one.
        day = w.today
        by_a = _capture(db, w.uid["A"], shared_name, -4321, day)
        by_c = _capture(db, w.uid["C"], shared_name, -4321, day)
        made += [by_a, by_c]
        assert _flags_as(db, w.uid["C"], by_c)[by_c.id] == [[]]
    finally:
        db.rollback()
        for p in made:
            db.query(Proposal).filter(Proposal.id == p.id).delete()
        db.commit()


def test_load_refs_sees_only_visible_liquid_accounts(leak_world, db):  # noqa: F811
    from backend.mcp_writes import _load_refs

    w = leak_world
    with scope.as_user(w.uid["B"]):
        accounts, _cats = _load_refs(db)
    assert w.accts["A_priv"].name.strip().casefold() not in accounts
    clash = {i for i, _n, _c in accounts[w.accts["shared"].name.strip().casefold()]}
    assert clash == {w.accts["shared"].id, w.accts["B_clash"].id}
    assert {i for hits in accounts.values() for i, _n, _c in hits if i in {a.id for a in w.accts.values()}} == set(
        w.visible_account_ids("B")
    )


# ---------------------------------------------------------------------------
# FX gap scan (review CR-01)
# ---------------------------------------------------------------------------
def test_fx_gap_scan_sees_only_visible_usd_rows(leak_world, db, monkeypatch):  # noqa: F811
    """A's unconverted USD day must not refuse B's totals or show up in B's error text."""
    import datetime as dt

    from backend import fx

    w = leak_world
    day = dt.datetime(1990, 1, 15)  # synthetic: no FX row exists this far back
    monkeypatch.setattr(fx, "_store_range", lambda *a, **k: 0)  # vendor never called
    with engine.begin() as c:
        acct_id = c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                 "VALUES (:n, 'liquid', 'USD', :o) RETURNING id"),
            {"n": f"zz48 A usd {w.hex}", "o": w.uid["A"]},
        ).scalar_one()
        tx_id = c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, "
                 "is_transfer, category_id) VALUES (:d, -1, 'USD', :c, 'zz48 fx gap', :a, false, :cat) "
                 "RETURNING id"),
            {"d": day, "c": w.category, "a": acct_id, "cat": w.category_id},
        ).scalar_one()
    try:
        lo, hi = dt.date(1990, 1, 1), dt.date(1990, 1, 31)
        with scope.as_user(w.uid["B"]):
            assert fx.ensure_flow_rates(db, lo, hi) == 0
        with scope.as_user(w.uid["A"]), pytest.raises(fx.FxUnavailable):
            fx.ensure_flow_rates(db, lo, hi)
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM transactions WHERE id = :i"), {"i": tx_id})
            c.execute(text("DELETE FROM accounts WHERE id = :i"), {"i": acct_id})


# ---------------------------------------------------------------------------
# Phase 49-02: the owned set, the owner-only loader, the confirm-path NotFound (D-03, D-04, D-05)
# ---------------------------------------------------------------------------

_OWNED_KEYS = {"A": ("A_priv", "A_same", "shared"), "B": ("B_priv", "B_same", "B_clash"), "C": (), "D": ()}


@pytest.mark.parametrize("v", ["A", "B", "C", "D"])
def test_owned_account_ids_sql_and_orm_agree(leak_world, db, v):  # noqa: F811
    w = leak_world
    want = sorted(w.accts[k].id for k in _OWNED_KEYS[v])
    with scope.as_user(w.uid[v]):
        orm = sorted(db.scalars(select(Account.id).where(Account.id.in_(scope.owned_account_ids()))))
        raw = _ids(f"SELECT id FROM accounts WHERE id IN {scope.OWNED_ACCOUNT_IDS}", **scope.uid_params())
    assert orm == raw == want


def test_owned_account_ids_and_loader_need_a_user(db):
    token = scope.CURRENT_USER_ID.set(None)
    try:
        for call in (scope.owned_account_ids, lambda: scope.require_owned_account(db, 1, "x")):
            with pytest.raises(RuntimeError, match="no user in context"):
                call()
    finally:
        scope.CURRENT_USER_ID.reset(token)


def test_require_owned_account_owner_member_foreign_and_missing(leak_world, db):  # noqa: F811
    w = leak_world
    shared, a_priv = w.accts["shared"].id, w.accts["A_priv"].id
    with scope.as_user(w.uid["A"]):
        assert scope.require_owned_account(db, shared, "no").id == shared
    with scope.as_user(w.uid["B"]):
        with pytest.raises(ValueError, match="^only the owner$") as member:
            scope.require_owned_account(db, shared, "only the owner")
        assert not isinstance(member.value, scope.NotFound)
        with pytest.raises(scope.NotFound) as foreign:
            scope.require_owned_account(db, a_priv, "only the owner")
        with pytest.raises(scope.NotFound) as missing:
            scope.require_owned_account(db, _MISSING["account"], "only the owner")
    assert str(foreign.value).replace(str(a_priv), "<id>") == str(missing.value).replace(
        str(_MISSING["account"]), "<id>")


def test_confirm_path_notfound_is_422(leak_world, db):  # noqa: F811
    from fastapi import HTTPException

    from backend.main import _execute_and_commit
    from backend.models import Proposal

    gone = _MISSING["account"]
    p = Proposal(operation="edit_account", status="pending",
                 payload={"operation": "edit_account", "rows": [{"id": gone, "before": {}, "after": {"name": "zz49 x"}}]})
    with scope.as_user(leak_world.uid["B"]), pytest.raises(HTTPException) as e:
        _execute_and_commit(db, p)
    assert e.value.status_code == 422 and str(gone) in e.value.detail


# ---------------------------------------------------------------------------
# D-11: account names, case-insensitive inside the caller's visible set
# ---------------------------------------------------------------------------

SAME_NAME_COPY = "That name would give someone two accounts with the same name. Choose another name"


def test_d11_rename_shared_refused_when_a_member_sees_the_name(leak_world, db):  # noqa: F811
    from backend.writes import apply_edit_account

    w = leak_world
    b_name = w.accts["B_priv"].name  # A can't see it; B, a member of the shared account, can
    with scope.as_user(w.uid["A"]), pytest.raises(ValueError) as e:
        apply_edit_account(db, w.accts["shared"].id, {"name": b_name.upper()}, None)
    assert str(e.value) == SAME_NAME_COPY


def test_d11_rename_shared_to_a_fresh_name_succeeds(leak_world, db):  # noqa: F811
    from backend.writes import apply_edit_account

    w = leak_world
    with scope.as_user(w.uid["A"]):
        acc = apply_edit_account(db, w.accts["shared"].id, {"name": f"zz49 fresh {w.hex}"}, None)
    assert acc.name == f"zz49 fresh {w.hex}"


def test_d11_create_a_name_only_someone_else_sees_is_allowed(leak_world, db):  # noqa: F811
    from backend.writes import apply_add_account

    w = leak_world
    with scope.as_user(w.uid["B"]):
        acc = apply_add_account(db, {"name": w.accts["A_priv"].name})
    assert acc.owner_user_id == w.uid["B"] and acc.id != w.accts["A_priv"].id


def test_d11_create_the_visible_name_in_upper_case_is_refused(leak_world, db):  # noqa: F811
    from backend.writes import apply_add_account

    w = leak_world
    up = w.accts["shared"].name.upper()
    with scope.as_user(w.uid["B"]), pytest.raises(ValueError) as e:
        apply_add_account(db, {"name": up})
    assert str(e.value) == f"An account named '{up}' already exists"


# ---------------------------------------------------------------------------
# require_transaction: a record by id is reachable only through a visible account (49-03, D-03)
# ---------------------------------------------------------------------------


def _tx_of(w, key: str) -> int:
    return next(t.id for t in w.txs if t.acct == key)


def test_require_transaction_returns_a_shared_record_to_every_member(leak_world, db):  # noqa: F811
    w = leak_world
    t = _tx_of(w, "shared")
    for v in ("A", "B", "C"):
        with scope.as_user(w.uid[v]):
            assert scope.require_transaction(db, t).id == t


def test_require_transaction_foreign_reads_like_missing(leak_world, db):  # noqa: F811
    w = leak_world
    t, gone = _tx_of(w, "A_priv"), 2_000_000_000
    with scope.as_user(w.uid["B"]):
        with pytest.raises(scope.NotFound) as foreign:
            scope.require_transaction(db, t)
        with pytest.raises(scope.NotFound) as missing:
            scope.require_transaction(db, gone)
        assert scope.require_transaction(db, _tx_of(w, "B_priv")).account_id == w.accts["B_priv"].id
    assert str(foreign.value).replace(str(t), "<id>") == str(missing.value).replace(str(gone), "<id>")
    assert str(missing.value) == f"Transaction {gone} not found"


def test_require_transaction_account_less_row_is_not_found(leak_world, db):  # noqa: F811
    w = leak_world
    with engine.begin() as c:
        i = c.execute(text("INSERT INTO transactions (date, amount, currency, is_transfer) "
                           "VALUES (now(), 1, 'IDR', false) RETURNING id")).scalar_one()
    try:
        with scope.as_user(w.uid["A"]), pytest.raises(scope.NotFound):
            scope.require_transaction(db, i)
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM transactions WHERE id = :i"), {"i": i})


# ---------------------------------------------------------------------------
# resolve_writable_account: the one exact-name resolver on write paths (49-03, WR-04)
# ---------------------------------------------------------------------------


def test_resolve_writable_account_own_hidden_and_ambiguous(leak_world, db):  # noqa: F811
    w = leak_world
    with scope.as_user(w.uid["B"]):
        assert scope.resolve_writable_account(db, w.accts["B_priv"].name).id == w.accts["B_priv"].id
        assert scope.resolve_writable_account(db, w.accts["A_priv"].name) is None  # reads like a missing name
        assert scope.resolve_writable_account(db, f"zz49 nowhere {uuid.uuid4().hex[:8]}") is None
        with pytest.raises(ValueError, match="more than one"):  # the shared account and B's twin
            scope.resolve_writable_account(db, w.accts["shared"].name)
    with scope.as_user(w.uid["C"]):  # C sees the shared account once
        assert scope.resolve_writable_account(db, w.accts["shared"].name).id == w.accts["shared"].id


# ---------------------------------------------------------------------------
# require_portfolio_event: an event by id is reachable only through its platform's owner (49-04, ISO-04)
# ---------------------------------------------------------------------------


def test_require_portfolio_event_returns_the_owners_event(leak_world, db):  # noqa: F811
    w = leak_world
    with scope.as_user(w.uid["B"]):
        assert scope.require_portfolio_event(db, w.event["B"][0]).id == w.event["B"][0]


def test_require_portfolio_event_foreign_reads_like_missing(leak_world, db):  # noqa: F811
    w = leak_world
    foreign, gone = w.event["A"][0], 2_000_000_000
    with scope.as_user(w.uid["B"]):
        with pytest.raises(scope.NotFound) as f:
            scope.require_portfolio_event(db, foreign)
        with pytest.raises(scope.NotFound) as m:
            scope.require_portfolio_event(db, gone)
    assert str(f.value).replace(str(foreign), "<id>") == str(m.value).replace(str(gone), "<id>")
    assert str(m.value) == f"Portfolio event {gone} not found"


# ---------------------------------------------------------------------------
# Proposal audience (Phase 50 D-04, D-05)
# ---------------------------------------------------------------------------


@pytest.fixture()
def scoped_proposals(leak_world):  # noqa: F811
    """Three proposals by A with scope arrays {shared}, {A_priv, shared} and {} (raw SQL); removed after."""
    w = leak_world
    ids = [uuid.uuid4() for _ in range(3)]
    arrays = [[w.accts["shared"].id], [w.accts["A_priv"].id, w.accts["shared"].id], []]
    with engine.begin() as c:
        for pid, arr in zip(ids, arrays):
            c.execute(text(
                "INSERT INTO proposals (id, token, operation, payload, status, expires_at, channel, "
                "created_by_user_id, scope_account_ids) VALUES (:i, :t, 'add_transaction', "
                "CAST('{}' AS jsonb), 'pending', now() + interval '1 day', 'chat', :o, :s)"),
                {"i": pid, "t": f"zz50aud{pid.hex}", "o": w.uid["A"], "s": arr})
    try:
        yield ids
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM proposals WHERE id = ANY(:ids)"), {"ids": ids})


def test_proposal_audience(leak_world, db, scoped_proposals):  # noqa: F811
    from backend.models import Proposal

    w, ids = leak_world, scoped_proposals
    want = {"A": set(ids), "B": {ids[0]}, "C": {ids[0]}, "D": set()}
    for v, expected in want.items():
        with scope.as_user(w.uid[v]):
            got = set(db.scalars(select(Proposal.id).where(Proposal.id.in_(ids), scope.proposal_audience())))
        assert got == expected, v


def test_require_proposal_audience(leak_world, db, scoped_proposals):  # noqa: F811
    w, ids = leak_world, scoped_proposals
    random = uuid.uuid4()
    with scope.as_user(w.uid["C"]):
        for lock in (False, True):
            assert scope.require_proposal(db, ids[0], lock=lock).id == ids[0]
            db.rollback()  # release the FOR UPDATE
        with pytest.raises(scope.NotFound) as missing:
            scope.require_proposal(db, random)
        for hidden_id in ids[1:]:
            with pytest.raises(scope.NotFound) as hidden:
                scope.require_proposal(db, hidden_id, lock=True)
            db.rollback()
            assert str(hidden.value).replace(str(hidden_id), "<id>") == str(missing.value).replace(str(random), "<id>")
