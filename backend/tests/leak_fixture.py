"""Four-user leak world for the Phase 48 harness (D-01, D-01a). Not a test module.

Everything here is synthetic: `zz48` names carrying a per-run hex, 1995 dates next to
dates relative to today, and 6-digit multiples of 1000 as amounts. Expected figures are
never typed: the tests derive them from the rows this module seeds (`World` helpers).
Rows are committed because tools and routes open their own sessions, and the fixture
only runs through backend/tests/conftest.py, which refuses the live database.

Cast (all non-admin):
  A  owns a private wallet, a same-name account, a platform with holdings, a thread ...
  B  owns the same kinds of rows, plus an account named exactly like A's shared one.
  C  is a second member of A's shared account and owns nothing (a JOIN fan-out doubles A's
     totals only when there are two members).
  D  owns nothing and is a member of nothing (the empty viewer).
Visibility: A sees private, same-name and shared; B sees private, same-name, clash and
shared; C sees shared; D sees nothing.
"""

import datetime
import json
import re
import secrets
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from sqlalchemy import text

from backend.db import engine

VIEWERS = ("A", "B", "C", "D")
_NO_ONE: frozenset = frozenset()


@dataclass(frozen=True)
class Acct:
    key: str
    id: int
    name: str
    visible_to: frozenset


@dataclass(frozen=True)
class Tx:
    id: int
    acct: str  # Acct.key
    date: datetime.datetime
    amount: Decimal
    merchant: str


@dataclass(frozen=True)
class Hold:
    ticker: str
    platform: str  # "A" or "B"
    quantity: Decimal
    price: Decimal  # the price that viewer-side valuation must use
    shared_ticker: bool = False


@dataclass(frozen=True)
class Extras:
    """Rows only the write harness needs (Phase 49 D-02). They live outside World.txs, tokens and
    numbers so the read harness's derived figures never see them."""
    pair_ids: tuple  # (A_priv leg id, shared leg id) of a transfer pair
    trade: tuple  # (cash-leg tx id, portfolio event id, ticker) of B's funded buy from the shared account
    adjustment_id: int  # B's balance adjustment on the shared account


@dataclass(frozen=True)
class InboxExtras:
    """Rows only the Phase 50 inbox cases need (D-02). Proposals come from the real proposers, so
    stamping and payload shapes track the code under test; none of it reaches leak_world."""
    shared_prop: uuid.UUID  # A's add_transaction naming only the shared account
    mixed_prop: uuid.UUID  # A's transfer from A_priv to the shared account
    funded_prop: uuid.UUID  # A's funded buy from the shared account on A's platform
    admin_id: int
    admin_acct: int  # admin-owned liquid account, shared with C
    mcp_prop: uuid.UUID  # the admin's MCP-channel proposal on admin_acct
    coupon: tuple  # (tx id, event id, ticker): B's coupon leg in the shared account
    a_message_id: uuid.UUID  # an assistant message in A's thread, linked to shared_prop (its request is A's seeded message)


@dataclass(repr=False)
class World:
    hex: str
    today: datetime.date
    uid: dict  # viewer -> user id
    headers: dict  # viewer -> {"X-Monai-Session": raw}
    category_id: int
    category: str
    accts: dict  # key -> Acct
    txs: list  # every seeded Tx
    platform_id: dict  # "A"/"B" -> id
    platform_name: dict
    holds: list  # every Hold, seeded for A and B
    p_fetched: Decimal  # P_f
    p_manual: Decimal  # P_m (A's manual row, newer than the fetched row)
    shared_ticker: str
    closed: dict  # "A"/"B" -> (id, realized_pnl)
    history: dict  # "A"/"B" -> (snapshot_date, market_value, cost_basis, ticker)
    correction: dict  # "A"/"B" -> (account name, amount, date)
    event: dict  # "A"/"B" -> (id, buy date, ticker)
    thread: dict  # "A"/"B" -> (id, title, message text, attachment filename)
    proposal: dict  # "A"/"B" -> (id, merchant)
    sub_merchant: dict  # "A"/"B" -> recurring merchant
    sub_amount: dict  # "A"/"B" -> Decimal
    # (token, visible_to) for names; (number, visible_to) for amounts of listed rows.
    tokens: list = field(default_factory=list)
    numbers: list = field(default_factory=list)
    extras: object = None  # Extras, set only by write_world (Phase 49); never read by the read harness
    inbox: object = None  # InboxExtras, set only by inbox_world (Phase 50); never read by the other harnesses

    def __repr__(self) -> str:
        return f"World(hex={self.hex})"

    # --- derived views -------------------------------------------------------
    def visible_accts(self, v: str) -> list:
        return [a for a in self.accts.values() if v in a.visible_to]

    def visible_account_ids(self, v: str) -> list:
        return sorted(a.id for a in self.visible_accts(v))

    def visible_tx(self, v: str) -> list:
        keys = {a.key for a in self.visible_accts(v)}
        return [t for t in self.txs if t.acct in keys]

    def balance(self, acct_key: str) -> Decimal:
        return sum((t.amount for t in self.txs if t.acct == acct_key), Decimal(0))

    def owned_platform_ids(self, v: str) -> list:
        return [self.platform_id[v]] if v in self.platform_id else []

    def holds_of(self, v: str) -> list:
        return [h for h in self.holds if h.platform == v]

    def hidden_tokens(self, v: str) -> set:
        """Names private to others (and to nobody, for a viewer who sees nothing)."""
        return {t for t, vis in self.tokens if v not in vis}

    def hidden_numbers(self, v: str) -> set:
        return {n for n, vis in self.numbers if v not in vis}

    def own_tokens(self, v: str) -> set:
        return {t for t, vis in self.tokens if v in vis}

    def private_tickers(self, v: str) -> list:
        return [h.ticker for h in self.holds_of(v) if not h.shared_ticker]


def has_number(blob: str, number: str) -> bool:
    """True when `number` appears as a whole numeric token (not inside a longer figure)."""
    return re.search(rf"(?<![\d.]){re.escape(number)}(?:\.0+)?(?!\d|\.\d)", blob) is not None


def _draw_amounts(n: int) -> list:
    """n distinct 6-digit multiples of 1000, so no sentinel string equals another."""
    pool = [k * 1000 for k in range(100, 1000)]
    picked = secrets.SystemRandom().sample(pool, n)
    assert len(set(picked)) == n
    return picked


def seed_world() -> tuple:
    """Insert the world; returns (World, user_ids). The caller tears down with `purge`."""
    from backend import users
    from backend.reconstruction import _SOURCE

    hx = secrets.token_hex(3)
    big = hx.upper()
    today = datetime.date.today()
    noon = datetime.time(12)

    def at(d: datetime.date) -> datetime.datetime:
        return datetime.datetime.combine(d, noon)

    amt = iter(_draw_amounts(40))
    uids: dict = {}
    headers: dict = {}
    with engine.begin() as c:
        for v in VIEWERS:
            uids[v] = c.execute(
                text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
                {"u": f"zz48{v.lower()}_{hx}"},
            ).scalar_one()
    for v in VIEWERS:
        raw, _ = users.create_session(uids[v], False)
        headers[v] = {"X-Monai-Session": raw}

    tokens: list = []
    numbers: list = []
    accts: dict = {}
    txs: list = []
    holds: list = []
    platform_id: dict = {}
    platform_name: dict = {}
    closed: dict = {}
    history: dict = {}
    correction: dict = {}
    event: dict = {}
    thread: dict = {}
    proposal: dict = {}
    sub_merchant: dict = {}
    sub_amount: dict = {}
    p_fetched = Decimal(next(amt))
    p_manual = Decimal(next(amt))
    shared_ticker = f"ZZ48S{big}"

    with engine.begin() as c:
        cat_name = f"zz48 cat {hx}"
        cat_id = c.execute(
            text("INSERT INTO categories (name, kind, is_system) VALUES (:n, 'expense', false) RETURNING id"),
            {"n": cat_name},
        ).scalar_one()

        owner_of: dict = {}

        def acct(key, name, owner, visible_to) -> Acct:
            owner_of[key] = owner
            i = c.execute(
                text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                     "VALUES (:n, 'liquid', 'IDR', :o) RETURNING id"),
                {"n": name, "o": uids[owner]},
            ).scalar_one()
            accts[key] = Acct(key, i, name, frozenset(visible_to))
            return accts[key]

        def tx(key, when, amount, merchant, vis):
            i = c.execute(
                text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, "
                     "is_transfer, category_id, created_by_user_id) "
                     "VALUES (:d, :a, 'IDR', :c, :m, :acct, false, :cat, :cb) RETURNING id"),
                {"d": when, "a": amount, "c": cat_name, "m": merchant, "acct": accts[key].id, "cat": cat_id,
                 "cb": uids[owner_of[key]]},  # D-16: the account's owner added every seeded row
            ).scalar_one()
            txs.append(Tx(i, key, when, Decimal(amount), merchant))
            tokens.append((merchant, frozenset(vis)))
            numbers.append((str(abs(amount)), frozenset(vis)))

        for v in ("A", "B"):
            x = v.lower()
            only = {v}
            name = f"zz48 {v} wallet {hx}"
            acct(f"{v}_priv", name, v, only)
            tokens.append((name, frozenset(only)))
            e1, e2, i1, sub, m1 = (next(amt) for _ in range(5))
            tx(f"{v}_priv", at(datetime.date(1995, 3, 10)), -e1, f"zz48{x} rent {hx}", only)
            tx(f"{v}_priv", at(datetime.date(1995, 3, 20)), -e2, f"zz48{x} food {hx}", only)
            tx(f"{v}_priv", at(datetime.date(1995, 4, 1)), i1, f"zz48{x} pay {hx}", only)
            sub_merchant[v] = f"zz48{x} sub {hx}"
            sub_amount[v] = Decimal(sub)
            for back in (60, 30, 0):
                tx(f"{v}_priv", at(today - datetime.timedelta(days=back)), -sub, sub_merchant[v], only)
            tx(f"{v}_priv", at(today), -m1, f"zz48{x} cafe {hx}", only)

            # Same-name pair: both users own `zz48 same`, with different amounts.
            same_name = f"zz48 same {hx}"
            acct(f"{v}_same", same_name, v, only)
            tx(f"{v}_same", at(datetime.date(1995, 5, 5)), next(amt), f"zz48{x} same {hx}", only)
            tokens.append((same_name, frozenset({"A", "B"})))

            # Platform, holding, price, event, closed position, snapshot, correction.
            pname = f"zz48 {v} plat {hx}"
            platform_name[v] = pname
            platform_id[v] = c.execute(
                text("INSERT INTO platforms (name, kind, currency, owner_user_id) "
                     "VALUES (:n, 'test', 'IDR', :o) RETURNING id"),
                {"n": pname, "o": uids[v]},
            ).scalar_one()
            tokens.append((pname, frozenset(only)))
            ticker = f"ZZ48{v}{big}"
            tokens.append((ticker, frozenset(only)))
            price, qty = Decimal(next(amt)), Decimal(4 if v == "A" else 7)
            c.execute(
                text("INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id) "
                     "VALUES (:t, :q, :p, 'IDR', 'other', :pl)"),
                {"t": ticker, "q": qty, "p": price, "pl": platform_id[v]},
            )
            holds.append(Hold(ticker, v, qty, price))
            c.execute(
                text("INSERT INTO price_cache (ticker, price, currency, source, fetched_at, owner_user_id) "
                     "VALUES (:t, :p, 'IDR', 'zz48feed', now() - interval '1 day', NULL)"),
                {"t": ticker, "p": price},
            )
            buy_date = datetime.date(1995, 2, 1)
            event[v] = (
                c.execute(
                    text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, "
                         "currency) VALUES (:d, :t, 'buy', :q, :p, :pl, 'IDR') RETURNING id"),
                    {"d": buy_date, "t": ticker, "q": qty, "p": price, "pl": platform_id[v]},
                ).scalar_one(),
                buy_date, ticker,
            )
            # The shared ticker: held by A and B, valued by the owner's own price.
            sq = Decimal(3 if v == "A" else 5)
            c.execute(
                text("INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id) "
                     "VALUES (:t, :q, :p, 'IDR', 'other', :pl)"),
                {"t": shared_ticker, "q": sq, "p": p_fetched, "pl": platform_id[v]},
            )
            holds.append(Hold(shared_ticker, v, sq, p_manual if v == "A" else p_fetched, True))

            pnl = next(amt)
            closed[v] = (
                c.execute(
                    text("INSERT INTO closed_positions (ticker, platform_id, realized_pnl, close_date, "
                         "owner_user_id) VALUES (:t, :pl, :r, '1995-06-01', :o) RETURNING id"),
                    {"t": f"ZZ48C{v}{big}", "pl": platform_id[v], "r": pnl, "o": uids[v]},
                ).scalar_one(),
                Decimal(pnl),
            )
            tokens.append((f"ZZ48C{v}{big}", frozenset(only)))
            numbers.append((str(pnl), frozenset(only)))
            snap_day = today - datetime.timedelta(days=10)
            mv, cb = next(amt), next(amt)
            c.execute(
                text("INSERT INTO portfolio_value_history (snapshot_date, ticker, quantity, market_value, "
                     "cost_basis, currency, platform_id, owner_user_id) "
                     "VALUES (:d, :t, :q, :mv, :cb, 'IDR', :pl, :o)"),
                {"d": snap_day, "t": ticker, "q": qty, "mv": mv, "cb": cb, "pl": platform_id[v], "o": uids[v]},
            )
            history[v] = (snap_day, Decimal(mv), Decimal(cb), ticker)
            numbers.append((str(mv), frozenset(only)))
            corr, corr_day = next(amt), today - datetime.timedelta(days=100)
            c.execute(
                text("INSERT INTO net_worth_corrections (source, orig_account, date, amount, owner_user_id) "
                     "VALUES (:s, :a, :d, :m, :o)"),
                {"s": _SOURCE, "a": name, "d": corr_day, "m": corr, "o": uids[v]},
            )
            correction[v] = (name, Decimal(corr), corr_day)

            # Thread with one message and one attachment, and a pending proposal.
            title = f"zz48 {v} thread {hx}"
            said = f"zz48{x} said hello {hx}"
            fname = f"zz48{x}-{hx}.csv"
            tid = c.execute(
                text("INSERT INTO threads (title, user_id) VALUES (:t, :u) RETURNING id"),
                {"t": title, "u": uids[v]},
            ).scalar_one()
            c.execute(
                text("INSERT INTO messages (thread_id, seq, role, content) VALUES (:t, 1, 'user', :c)"),
                {"t": tid, "c": said},
            )
            c.execute(
                text("INSERT INTO attachments (thread_id, filename, mime, kind, size_bytes, sha256, parse_status) "
                     "VALUES (:t, :f, 'text/csv', 'csv', 10, :h, 'ok')"),
                {"t": tid, "f": fname, "h": secrets.token_hex(32)},
            )
            thread[v] = (tid, title, said, fname)
            tokens += [(title, frozenset(only)), (said, frozenset(only)), (fname, frozenset(only))]
            pmerch = f"zz48{x} proposal {hx}"
            pid = uuid.uuid4()
            c.execute(
                text("INSERT INTO proposals (id, token, operation, payload, status, expires_at, channel, "
                     "created_by_user_id) VALUES (:i, :tok, 'add_transaction', CAST(:p AS jsonb), 'pending', "
                     "now() + interval '1 day', 'chat', :o)"),
                {"i": pid, "tok": f"zz48tok{x}{hx}{secrets.token_hex(4)}", "o": uids[v],
                 "p": json.dumps({"operation": "add_transaction", "rows": [
                     {"date": "1995-05-05", "amount": -1000, "account": name, "merchant": pmerch}]})},
            )
            proposal[v] = (pid, pmerch)
            tokens.append((pmerch, frozenset(only)))

        # Manual price: ticker held by both; a fetched row and a newer A-owned manual row.
        c.execute(
            text("INSERT INTO price_cache (ticker, price, currency, source, fetched_at, owner_user_id) "
                 "VALUES (:t, :p, 'IDR', 'zz48feed', now() - interval '2 days', NULL)"),
            {"t": shared_ticker, "p": p_fetched},
        )
        c.execute(
            text("INSERT INTO price_cache (ticker, price, currency, source, fetched_at, owner_user_id) "
                 "VALUES (:t, :p, 'IDR', 'manual', now() - interval '1 hour', :o)"),
            {"t": shared_ticker, "p": p_manual, "o": uids["A"]},
        )
        tokens.append((shared_ticker, frozenset({"A", "B"})))

        # Shared account: owned by A, B and C are members, so a JOIN doubles A's totals.
        shared_name = f"zz48 shared {hx}"
        acct("shared", shared_name, "A", {"A", "B", "C"})
        for member in ("B", "C"):
            c.execute(
                text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                {"a": accts["shared"].id, "u": uids[member]},
            )
        both = {"A", "B", "C"}
        tx("shared", at(datetime.date(1995, 7, 7)), -next(amt), f"zz48 joint rent {hx}", both)
        tx("shared", at(today), -next(amt), f"zz48 joint cafe {hx}", both)
        tokens.append((shared_name, frozenset(both)))
        # Clash: B owns an account whose name equals the shared one.
        acct("B_clash", shared_name, "B", {"B"})
        tx("B_clash", at(datetime.date(1995, 8, 8)), -next(amt), f"zz48b clash {hx}", {"B"})

    return World(
        hex=hx, today=today, uid=uids, headers=headers, category_id=cat_id, category=cat_name,
        accts=accts, txs=txs, platform_id=platform_id, platform_name=platform_name, holds=holds,
        p_fetched=p_fetched, p_manual=p_manual, shared_ticker=shared_ticker, closed=closed,
        history=history, correction=correction, event=event, thread=thread, proposal=proposal,
        sub_merchant=sub_merchant, sub_amount=sub_amount, tokens=tokens, numbers=numbers,
    ), list(uids.values())


def seed_write_extras(w: World) -> Extras:
    """Insert the rows the write cases need (Phase 49 D-02): a transfer pair between A's private
    account and the shared one, B's funded buy from the shared account, and B's adjustment on it.
    Raw parameterized SQL in the shape writes.py produces; created_by is the acting user."""
    a_priv, shared = w.accts["A_priv"].id, w.accts["shared"].id
    a_uid, b_uid = w.uid["A"], w.uid["B"]
    pair_amt, buy_amt, adj_amt, qty, price = _draw_amounts(5)
    when = datetime.datetime(1995, 9, 9, 12)
    ticker = w.event["B"][2]
    ins = ("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
           "created_by_user_id) VALUES (:d, :a, 'IDR', :c, :m, :acct, true, :cb) RETURNING id")
    with engine.begin() as c:
        def leg(amount, acct, category, merchant, cb) -> int:
            return c.execute(text(ins), {"d": when, "a": amount, "c": category, "m": merchant,
                                         "acct": acct, "cb": cb}).scalar_one()

        out_leg = leg(-pair_amt, a_priv, "Transfer", f"zz49 move out {w.hex}", a_uid)
        in_leg = leg(pair_amt, shared, "Transfer", f"zz49 move in {w.hex}", a_uid)
        c.execute(text("UPDATE transactions SET transfer_pair_id = :p WHERE id IN (:a, :b)"),
                  {"p": out_leg, "a": out_leg, "b": in_leg})
        cash = leg(-buy_amt, shared, "Investment", f"zz49 trade {w.hex}", b_uid)
        ev = c.execute(
            text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, "
                 "currency, transaction_id, source_account_id) "
                 "VALUES (:d, :t, 'buy', :q, :p, :pl, 'IDR', :tx, :src) RETURNING id"),
            {"d": when.date(), "t": ticker, "q": qty, "p": price, "pl": w.platform_id["B"],
             "tx": cash, "src": shared},
        ).scalar_one()
        adj = leg(adj_amt, shared, "Adjustment", f"zz49 adjust {w.hex}", b_uid)
    return Extras(pair_ids=(out_leg, in_leg), trade=(cash, ev, ticker), adjustment_id=adj)


def purge(user_ids: list) -> None:
    """Delete everything the four users own, children first. Keyed by owner id, so rows a
    later test creates while acting as one of these users go too. The zz48 category and
    tickers are named by prefix, so a half-seeded run is cleaned as well."""
    if not user_ids:
        return
    p = {"u": user_ids}
    with engine.begin() as c:
        for sql in (
            "UPDATE proposals SET supersedes_id = NULL WHERE created_by_user_id = ANY(:u)",
            "DELETE FROM proposals WHERE created_by_user_id = ANY(:u)",
            "DELETE FROM attachments WHERE thread_id IN (SELECT id FROM threads WHERE user_id = ANY(:u))",
            "DELETE FROM messages WHERE thread_id IN (SELECT id FROM threads WHERE user_id = ANY(:u))",
            "DELETE FROM threads WHERE user_id = ANY(:u)",
            "DELETE FROM price_cache WHERE owner_user_id = ANY(:u) OR ticker LIKE 'ZZ48%'",
            "DELETE FROM closed_positions WHERE owner_user_id = ANY(:u)",
            "DELETE FROM portfolio_value_history WHERE owner_user_id = ANY(:u)",
            "DELETE FROM net_worth_corrections WHERE owner_user_id = ANY(:u)",
            "DELETE FROM portfolio_events WHERE platform_id IN (SELECT id FROM platforms WHERE owner_user_id = ANY(:u))",
            "DELETE FROM holdings WHERE platform_id IN (SELECT id FROM platforms WHERE owner_user_id = ANY(:u))",
            "DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE owner_user_id = ANY(:u))",
            "DELETE FROM account_members WHERE user_id = ANY(:u)",
            "DELETE FROM accounts WHERE owner_user_id = ANY(:u)",
            "DELETE FROM platforms WHERE owner_user_id = ANY(:u)",
            "DELETE FROM categories WHERE name LIKE 'zz48 cat %'",
            "DELETE FROM users WHERE id = ANY(:u)",  # sessions cascade
        ):
            c.execute(text(sql), p)


@pytest.fixture(scope="module")
def leak_world():
    """Seed the four-user world once per module and always tear it down."""
    user_ids: list = []
    try:
        world, user_ids = seed_world()
        yield world
    finally:
        if not user_ids:  # seeding failed midway: the run's users carry the zz48 prefix
            with engine.connect() as c:
                user_ids = list(c.execute(text("SELECT id FROM users WHERE username ~ '^zz48[a-d]_'")).scalars())
        purge(user_ids)


@pytest.fixture()
def write_world():
    """A fresh world per test for the write half (Phase 49 D-01): a red write really lands, so a
    shared world would make later cases pass or fail for the wrong reason. Always purged."""
    user_ids: list = []
    try:
        world, user_ids = seed_world()
        world.extras = seed_write_extras(world)
        yield world
    finally:
        if not user_ids:
            with engine.connect() as c:
                user_ids = list(c.execute(text("SELECT id FROM users WHERE username ~ '^zz48[a-d]_'")).scalars())
        purge(user_ids)


def seed_inbox_extras(w: World) -> InboxExtras:
    """Phase 50 rows (D-02). Proposals go through the real proposers under scope.as_user, so later
    stamping is exercised end to end; the admin's account, B's coupon leg and the message link are
    raw parameterized SQL. Names carry the world's hex, dates are 1995, amounts are round."""
    from backend import mcp_writes, scope, tools, users

    shared = w.accts["shared"]
    a1, a2, a3, a4, a5, coupon_amt = _draw_amounts(6)
    admin = users.admin_user_id()
    admin_name = f"zz50 admin shared {w.hex}"

    def made(result: dict) -> uuid.UUID:
        assert "proposal_id" in result, f"the fixture's own proposal was refused: {result}"
        return uuid.UUID(result["proposal_id"])

    with scope.as_user(w.uid["A"]):
        shared_prop = made(tools.propose_add_transaction("1995-11-11", -a1, shared.name, merchant=f"zz50 shared {w.hex}"))
        mixed_prop = made(tools.propose_add_transfer(w.accts["A_priv"].name, shared.name, a2, date="1995-11-12"))
        funded_prop = made(tools.propose_add_funded_buy(
            shared.name, w.platform_id["A"], w.private_tickers("A")[0], 2, a3, a3 * 2, date="1995-11-13"))
    ticker = w.private_tickers("B")[0]
    with engine.begin() as c:
        admin_acct = c.execute(
            text("INSERT INTO accounts (name, type, currency, owner_user_id) "
                 "VALUES (:n, 'liquid', 'IDR', :o) RETURNING id"), {"n": admin_name, "o": admin}).scalar_one()
        c.execute(text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                  {"a": admin_acct, "u": w.uid["C"]})
        coupon_tx = c.execute(
            text("INSERT INTO transactions (date, amount, currency, category, merchant, account_id, is_transfer, "
                 "created_by_user_id) VALUES (:d, :a, 'IDR', 'Investment income', :m, :acct, false, :cb) RETURNING id"),
            {"d": datetime.datetime(1995, 11, 14, 12), "a": coupon_amt, "m": f"Coupon {ticker}",
             "acct": shared.id, "cb": w.uid["B"]}).scalar_one()
        coupon_ev = c.execute(
            text("INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, currency, "
                 "transaction_id) VALUES (:d, :t, 'dividend', 1, :p, :pl, 'IDR', :tx) RETURNING id"),
            {"d": datetime.date(1995, 11, 14), "t": ticker, "p": coupon_amt, "pl": w.platform_id["B"],
             "tx": coupon_tx}).scalar_one()
        message = c.execute(  # the answer to A's seeded message, so the card's `request` is that message
            text("INSERT INTO messages (thread_id, seq, role, content) VALUES (:t, 2, 'assistant', :c) RETURNING id"),
            {"t": w.thread["A"][0], "c": f"zz50 answer {w.hex}"}).scalar_one()
        c.execute(text("UPDATE proposals SET message_id = :m WHERE id = :p"), {"m": message, "p": shared_prop})
    raw, _ = users.create_session(admin, False)  # purged by inbox_world; lets a case act as the admin
    w.uid["ADMIN"], w.headers["ADMIN"] = admin, {"X-Monai-Session": raw}
    with scope.as_user(admin):
        mcp_prop = made(mcp_writes.propose_transactions(
            [mcp_writes.TxnRow(date="1995-11-15", amount=-a4, account=admin_name, merchant=f"zz50 mcp {w.hex}")]))
    return InboxExtras(shared_prop, mixed_prop, funded_prop, admin, admin_acct, mcp_prop,
                       (coupon_tx, coupon_ev, ticker), message)


def purge_admin_rows(hx: str) -> None:
    """Delete what the admin owns in an inbox world: proposals whose payload carries the run hex,
    then the zz50 account with its records and members. Keyed by hex, so a half-seeded run is cleaned."""
    with engine.begin() as c:
        for sql in (
            "UPDATE proposals SET supersedes_id = NULL WHERE payload::text LIKE :h",
            "DELETE FROM proposals WHERE payload::text LIKE :h AND created_by_user_id IN (SELECT id FROM users WHERE is_admin)",
            "DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE name LIKE :a)",
            "DELETE FROM account_members WHERE account_id IN (SELECT id FROM accounts WHERE name LIKE :a)",
            "DELETE FROM accounts WHERE name LIKE :a",
        ):
            c.execute(text(sql), {"h": f"%{hx}%", "a": f"zz50 admin shared {hx}"})


@pytest.fixture()
def inbox_world():
    """A fresh world plus the Phase 50 extras per test (D-02): a red decision really applies, so
    nothing may be shared between cases. The admin's rows are removed before purge(), always."""
    user_ids: list = []
    hx = None
    with engine.connect() as c:
        started = c.execute(text("SELECT now()")).scalar_one()
    try:
        world, user_ids = seed_world()
        hx = world.hex
        world.inbox = seed_inbox_extras(world)
        yield world
    finally:
        if hx:
            purge_admin_rows(hx)
        with engine.begin() as c:
            c.execute(text("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE is_admin) "
                           "AND created_at >= :s"), {"s": started})
        if not user_ids:
            with engine.connect() as c:
                user_ids = list(c.execute(text("SELECT id FROM users WHERE username ~ '^zz48[a-d]_'")).scalars())
        purge(user_ids)
