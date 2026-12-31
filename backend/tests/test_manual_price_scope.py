"""
Phase 48 (ISO-09): a manual price values only its owner's holdings.

Two synthetic non-admin users (zz48 names) each hold the same tickers on their own
platforms. A fetched price_cache row (owner NULL) is shared; a manual row belongs to the
user who set it. Synthetic values only, test database only; everything seeded is deleted
in FK order by owner id and ticker.
"""

import datetime as dt
import secrets
from decimal import Decimal

import pytest
from sqlalchemy import text

from backend import scope, users
from backend.db import SessionLocal, engine
from backend.models import FxRateCache, Holding, Platform, PriceCache
from backend.portfolio import portfolio_summary, snapshot_all_holdings

QTY = Decimal("3.5")


def _utc(minutes_ago: float) -> dt.datetime:
    # Read the clock per call: an import-time NOW ages past the 5 minute TTL in a 13 minute full run.
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)


@pytest.fixture()
def world():
    """Users X and Y, each with a platform; tickers are added per test through hold()."""
    tag = secrets.token_hex(3)
    ids, tickers, fx_dates = {}, [], []
    with engine.begin() as c:
        for who in ("X", "Y"):
            ids[who] = c.execute(
                text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
                {"u": f"zz48_{who.lower()}_{tag}"},
            ).scalar_one()
    plats = {}
    with SessionLocal() as db:
        for who in ("X", "Y"):
            p = Platform(name=f"zz48 plat {who} {tag}", kind="brokerage", owner_user_id=ids[who])
            db.add(p)
            db.flush()
            plats[who] = p.id
        db.commit()

    class W:
        pass

    w = W()
    w.ids, w.plats, w.tag, w.fx_dates = ids, plats, tag, fx_dates

    def ticker(name: str) -> str:
        t = f"ZZ48{name}{tag}".upper()
        tickers.append(t)
        return t

    def hold(t: str, who: str):
        with SessionLocal() as db:
            db.add(Holding(ticker=t, quantity=QTY, avg_cost=Decimal("100"), currency="IDR",
                           asset_type="crypto", platform_id=plats[who]))
            db.commit()

    def price(t: str, amount: str, source: str, minutes_ago: float, owner: str | None = None, at=None):
        with SessionLocal() as db:
            db.add(PriceCache(ticker=t, price=Decimal(amount), currency="IDR", source=source,
                              fetched_at=at or _utc(minutes_ago),
                              owner_user_id=ids[owner] if owner else None))
            db.commit()

    def held(who: str, t: str) -> dict:
        with SessionLocal() as db, scope.as_user(ids[who]):
            summary = portfolio_summary(db)
        return next(h for g in summary["groups"] if g["platform_id"] == plats[who] for h in g["holdings"] if h["ticker"] == t)

    w.ticker, w.hold, w.price, w.held = ticker, hold, price, held
    yield w
    with engine.begin() as c:
        pids = list(plats.values())
        c.execute(text("DELETE FROM portfolio_value_history WHERE ticker = ANY(:t)"), {"t": tickers})
        c.execute(text("DELETE FROM holdings WHERE platform_id = ANY(:p)"), {"p": pids})
        c.execute(text("DELETE FROM price_cache WHERE ticker = ANY(:t)"), {"t": tickers})
        c.execute(text("DELETE FROM fx_rate_cache WHERE rate_date = ANY(:d)"), {"d": fx_dates})
        c.execute(text("DELETE FROM platforms WHERE id = ANY(:p)"), {"p": pids})
        uids = list(ids.values())
        c.execute(text("DELETE FROM sessions WHERE user_id = ANY(:u)"), {"u": uids})
        c.execute(text("DELETE FROM users WHERE id = ANY(:u)"), {"u": uids})


def test_other_users_manual_price_never_values_my_holding(world):
    t = world.ticker("A")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "1000.00", "coingecko", 2)
    world.price(t, "2000.00", "manual", 1, owner="X")
    y, x = world.held("Y", t), world.held("X", t)
    assert Decimal(str(y["current_price"])) == Decimal("1000.00") and y["price_source"] == "coingecko"
    assert Decimal(str(x["current_price"])) == Decimal("2000.00") and x["price_source"] == "manual"


def test_each_owner_gets_their_own_manual_price(world):
    t = world.ticker("B")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "3000.00", "manual", 2, owner="X")
    world.price(t, "4000.00", "manual", 1, owner="Y")  # newer than X's
    world.price(t, "5000.00", "manual", 0.5, owner="X")  # newest overall, still X's
    assert Decimal(str(world.held("X", t)["current_price"])) == Decimal("5000.00")
    assert Decimal(str(world.held("Y", t)["current_price"])) == Decimal("4000.00")


def test_only_foreign_manual_price_means_no_price(world):
    t = world.ticker("C")
    world.hold(t, "Y")
    world.price(t, "7000.00", "manual", 1, owner="X")
    y = world.held("Y", t)
    assert y["current_price"] is None and y["current_value"] is None and y["price_source"] is None


def test_equal_fetched_at_higher_id_wins(world):
    t = world.ticker("D")
    world.hold(t, "X")
    world.hold(t, "Y")
    at = _utc(1)
    world.price(t, "1100.00", "coingecko", 0, at=at)
    world.price(t, "2200.00", "manual", 0, owner="X", at=at)  # same instant, higher id
    assert Decimal(str(world.held("X", t)["current_price"])) == Decimal("2200.00")
    assert Decimal(str(world.held("Y", t)["current_price"])) == Decimal("1100.00")


def test_staleness_follows_the_owner_aware_row(world):
    t = world.ticker("E")  # crypto TTL is 5 minutes
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "1000.00", "coingecko", 10)  # 5 minutes past the TTL
    world.price(t, "2000.00", "manual", 0.5, owner="X")
    assert world.held("Y", t)["is_stale"] is True
    x = world.held("X", t)
    assert x["is_stale"] is False and x["price_source"] == "manual"
    world.price(t, "1050.00", "coingecko", 1)  # fetched row 4 minutes inside the TTL
    y = world.held("Y", t)
    assert y["is_stale"] is False and y["price_source"] == "coingecko"


def test_value_is_quantity_times_chosen_price(world):
    t = world.ticker("F")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "1234.56", "coingecko", 2)
    world.price(t, "9876.54", "manual", 1, owner="X")
    assert world.held("X", t)["current_value"] == QTY * Decimal("9876.54")
    assert world.held("Y", t)["current_value"] == QTY * Decimal("1234.56")


def test_snapshot_values_each_holding_with_its_owners_price(world):
    t = world.ticker("G")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "1000.00", "coingecko", 2)
    world.price(t, "2000.00", "manual", 1, owner="X")
    with SessionLocal() as db:
        for who in ("X", "Y"):  # the job runs once per user and sees that user's holdings only
            with scope.as_user(world.ids[who]):
                snapshot_all_holdings(db)
                db.flush()
        rows = db.execute(
            text("SELECT platform_id, market_value, owner_user_id FROM portfolio_value_history WHERE ticker = :t"),
            {"t": t},
        ).all()
        db.rollback()
    got = {r.platform_id: (r.market_value, r.owner_user_id) for r in rows}
    assert got[world.plats["X"]] == (QTY * Decimal("2000.00"), world.ids["X"])
    assert got[world.plats["Y"]] == (QTY * Decimal("1000.00"), world.ids["Y"])


def test_fetched_prices_and_fx_stay_shared(world, authed):
    t = world.ticker("H")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "1500.00", "coingecko", 1)
    assert world.held("X", t)["current_price"] == world.held("Y", t)["current_price"]

    day = dt.date(1995, 1, 2)
    world.fx_dates.append(day)
    with SessionLocal() as db:
        db.add(FxRateCache(rate_date=day, base_currency="USD", quote_currency="IDR",
                           rate=Decimal("2300"), source="ecb"))
        db.commit()
    bodies = []
    for who in ("X", "Y"):
        raw, _ = users.create_session(world.ids[who], False)
        r = authed.get("/fx/rate", params={"currency": "USD", "on": day.isoformat()},
                       headers={"X-Monai-Session": raw})
        assert r.status_code == 200, r.text
        bodies.append(r.json())
    assert bodies[0] == bodies[1] and bodies[0]["rate"] is not None


def test_refresh_ignores_another_users_manual_price(world, monkeypatch):
    """X's fresh manual price makes X's ticker fresh, never Y's: Y's is still fetched."""
    from backend import prices

    t = world.ticker("I")
    world.hold(t, "X")
    world.hold(t, "Y")
    world.price(t, "2000.00", "manual", 0.5, owner="X")
    calls = []
    monkeypatch.setitem(prices.PRICE_ADAPTERS, "crypto", lambda ticker: calls.append(ticker))
    with SessionLocal() as db:
        mine = prices.refresh_all_prices(db, platform_ids=[world.plats["X"]])
        assert mine == {"refreshed": 0, "skipped": 1, "failed": 0} and calls == []
        other = prices.refresh_all_prices(db, platform_ids=[world.plats["Y"]])
        assert other == {"refreshed": 0, "skipped": 0, "failed": 1} and calls == [t]
        db.rollback()
