"""
Price-adapter tests (Plan 04 — filled from the Wave-0 RED scaffold).

Adapters NEVER raise: on any HTTP/parse error they return None so the caller
falls back to the last price_cache row (INV-02/03, Pitfall 2). `is_stale`
respects the per-asset-type TTL (INV-05). All mocked — no live network.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text


def test_fetch_crypto_price(monkeypatch):
    """Known coin-id → (Decimal, 'coingecko'); unknown ticker → None; HTTPError → None."""
    from backend import prices

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"bitcoin": {"idr": 1_500_000_000}}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    result = prices.fetch_crypto_price("BTC")
    assert result == (Decimal("1500000000"), "coingecko")
    assert isinstance(result[0], Decimal)

    # Unknown ticker never hits the network — resolves to None via the fixed map.
    assert prices.fetch_crypto_price("NOTACOIN") is None

    # HTTPError is swallowed — adapter returns None, never raises.
    def _boom(*a, **k):
        raise httpx.HTTPError("boom")

    monkeypatch.setattr(httpx, "get", _boom)
    assert prices.fetch_crypto_price("BTC") is None


def test_fetch_crypto_price_explicit_coin_id(monkeypatch):
    """Explicit coin_id overrides the symbol map — works for unknown tickers too."""
    from backend import prices

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"bittensor": {"idr": 4_200_000_000}}

    captured = {}

    def _get(url, params, timeout):
        captured.update(params)
        return _Resp()

    monkeypatch.setattr(httpx, "get", _get)
    result = prices.fetch_crypto_price("TAO", coin_id="bittensor")
    assert result == (Decimal("4200000000"), "coingecko")
    assert captured["ids"] == "bittensor"


def test_fetch_crypto_price_no_coin_id_falls_back_to_map(monkeypatch):
    """coin_id=None, known ticker -> falls back to TICKER_TO_COINGECKO_ID (regression guard)."""
    from backend import prices

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"bitcoin": {"idr": 1_500_000_000}}

    captured = {}

    def _get(url, params, timeout):
        captured.update(params)
        return _Resp()

    monkeypatch.setattr(httpx, "get", _get)
    result = prices.fetch_crypto_price("BTC", coin_id=None)
    assert result == (Decimal("1500000000"), "coingecko")
    assert captured["ids"] == "bitcoin"


def test_fetch_crypto_price_unknown_ticker_no_coin_id_is_none(monkeypatch):
    """No coin_id + unknown ticker -> None, no outbound call (no fabrication)."""
    from backend import prices

    def _boom(*a, **k):
        raise AssertionError("must not call the network with no resolved coin id")

    monkeypatch.setattr(httpx, "get", _boom)
    assert prices.fetch_crypto_price("NOTACOIN", coin_id=None) is None
    assert prices.fetch_crypto_price("NOTACOIN", coin_id="") is None


def test_fetch_idx_price_fallback(monkeypatch):
    """yfinance raising → None (fallback contract, INV-03) — never raises."""
    import yfinance as yf

    from backend import prices

    def _boom(*a, **k):
        raise RuntimeError("yahoo down")

    monkeypatch.setattr(yf, "Ticker", _boom)
    assert prices.fetch_idx_price("BBCA") is None

    # Non-alphanumeric ticker short-circuits to None before any outbound call.
    assert prices.fetch_idx_price("../evil") is None


def test_fetch_idx_price_success(monkeypatch):
    """fast_info['lastPrice'] → (Decimal, 'yfinance')."""
    import yfinance as yf

    from backend import prices

    class _Ticker:
        def __init__(self, symbol):
            assert symbol == "BBCA.JK"
            self.fast_info = {"lastPrice": 6175.0}

    monkeypatch.setattr(yf, "Ticker", _Ticker)
    assert prices.fetch_idx_price("BBCA") == (Decimal("6175.0"), "yfinance")


def test_fetch_manual_price_is_none():
    from backend import prices

    assert prices.fetch_manual_price("ANYTHING") is None


def test_override_requires_api_key(client, api_key):
    """POST /prices/override without the header → 401 (T-05-04-AC).

    The api_key fixture configures a non-empty server key (so auth is enforced);
    the request deliberately omits the MONAI_API_KEY header.
    """
    resp = client.post("/prices/override", json={"ticker": "BTC", "price": 100})
    assert resp.status_code == 401


def test_override_rejects_nonpositive_price(client, api_key):
    """Negative/zero price → 422 at the schema boundary (V5, T-05-04-INP)."""
    headers = {"MONAI_API_KEY": api_key}
    assert client.post("/prices/override", json={"ticker": "BTC", "price": -5}, headers=headers).status_code == 422
    assert client.post("/prices/override", json={"ticker": "BTC", "price": 0}, headers=headers).status_code == 422


def test_refresh_tolerates_failing_ticker(client, api_key, monkeypatch):
    """POST /prices/refresh does not 500 when a ticker fetch fails (Pitfall 2).

    refresh_all_prices already swallows per-ticker failures (adapters return
    None); here we assert the endpoint returns 200 with count fields even when
    every fetch 'fails'.
    """
    import backend.main as main_mod

    def _all_fail(db, *, force=False, **_scope):
        return {"refreshed": 0, "skipped": 0, "failed": 3}

    # Patch the name the route imports lazily from backend.prices.
    import backend.prices as prices_mod
    monkeypatch.setattr(prices_mod, "refresh_all_prices", _all_fail)

    resp = client.post("/prices/refresh", headers={"MONAI_API_KEY": api_key})
    assert resp.status_code == 200
    assert resp.json()["failed"] == 3


def test_refresh_requires_api_key(client, api_key):
    """POST /prices/refresh without the header → 401 (T-05-04-AC)."""
    assert client.post("/prices/refresh").status_code == 401


# ---------------------------------------------------------------------------
# Quick 260711-rb2: multi-platform dedup — same ticker, two platforms, one fetch
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def db_available():
    from backend.db import engine
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:
        pytest.skip(f"Postgres not available: {e}")
    return True


@pytest.fixture()
def db_session(db_available):
    from backend.db import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def test_refresh_dedups_same_ticker_across_platforms(db_session, monkeypatch):
    """Two holdings, same ticker, on different platforms -> the crypto adapter
    is called ONCE for that ticker; both positions read the same cached price
    via the shared price_cache (price is platform-independent, D-07)."""
    from decimal import Decimal

    from backend.models import Holding, Platform, PriceCache
    from backend import prices as prices_mod

    ticker = "DEDUPBTC01"
    db_session.query(PriceCache).filter(PriceCache.ticker == ticker).delete()
    db_session.query(Holding).filter(Holding.ticker == ticker).delete()
    db_session.commit()

    def _make_plat(name):
        existing = db_session.query(Platform).filter(Platform.name == name).first()
        if existing:
            return existing.id
        p = Platform(name=name, kind="exchange")
        db_session.add(p)
        db_session.commit()
        db_session.refresh(p)
        return p.id

    plat_a = _make_plat("TestDedupPlatformA")
    plat_b = _make_plat("TestDedupPlatformB")

    db_session.add(Holding(ticker=ticker, quantity=Decimal("1"), avg_cost=Decimal("100"),
                           currency="IDR", asset_type="crypto", platform_id=plat_a))
    db_session.add(Holding(ticker=ticker, quantity=Decimal("2"), avg_cost=Decimal("200"),
                           currency="IDR", asset_type="crypto", platform_id=plat_b))
    db_session.commit()

    calls: dict[str, int] = {}

    def _fake_fetch(t, coin_id=None):
        calls[t] = calls.get(t, 0) + 1
        return (Decimal("999"), "coingecko")

    # refresh_all_prices does `adapter is fetch_crypto_price` (an identity check
    # against the module GLOBAL, resolved at call time) before calling
    # fetch_crypto_price(ticker, coin_id) with the coin_id kwarg — but
    # PRICE_ADAPTERS["crypto"] was bound to the ORIGINAL function object at
    # import time, so patching prices_mod.fetch_crypto_price alone does not
    # change what PRICE_ADAPTERS.get("crypto") returns. Patch BOTH the module
    # global (so the identity check still matches the object actually called)
    # and the dict entry (so that object routes to our fake).
    monkeypatch.setattr(prices_mod, "fetch_crypto_price", _fake_fetch)
    monkeypatch.setitem(prices_mod.PRICE_ADAPTERS, "crypto", _fake_fetch)

    try:
        prices_mod.refresh_all_prices(db_session, force=True)
        # force=True touches EVERY holding in the shared DB (real crypto tickers
        # included), so assert per-ticker: our shared ticker is fetched exactly
        # once despite its two holdings — that's the dedup. flush (not commit) so
        # the pending price_cache row is queryable without persisting fakes.
        db_session.flush()
        assert calls.get(ticker) == 1, "adapter must be called once for the shared ticker, not per holding"
        rows = db_session.query(PriceCache).filter(PriceCache.ticker == ticker).all()
        assert len(rows) == 1
        assert rows[0].price == Decimal("999")
    finally:
        # Discard ALL pending fake-price writes (force touched every ticker) so
        # the user's real price_cache is never polluted with the 999 stub.
        db_session.rollback()
        db_session.query(PriceCache).filter(PriceCache.ticker == ticker).delete()
        db_session.query(Holding).filter(Holding.ticker == ticker).delete()
        db_session.commit()


def test_is_stale_respects_ttl():
    """Fresh within TTL → False; past TTL → True; missing → True (INV-05)."""
    from backend import prices

    now = datetime.now(timezone.utc)
    # crypto TTL is 5 min
    assert prices.is_stale(now - timedelta(minutes=2), "crypto") is False
    assert prices.is_stale(now - timedelta(minutes=10), "crypto") is True
    # idx_stock TTL is 1 day
    assert prices.is_stale(now - timedelta(hours=2), "idx_stock") is False
    assert prices.is_stale(now - timedelta(days=2), "idx_stock") is True
    # missing timestamp is always stale
    assert prices.is_stale(None, "crypto") is True
    # naive timestamp treated as UTC (no crash)
    assert prices.is_stale(now.replace(tzinfo=None) - timedelta(minutes=10), "crypto") is True


# ---------------------------------------------------------------------------
# Phase 52 Plan 03: the refresh covers the caller's holdings and stops at a cap
# ---------------------------------------------------------------------------

@pytest.fixture()
def price_world(db_session, monkeypatch):
    """Two platforms of the admin with one ticker each, and fake adapters for every asset type."""
    import secrets
    import threading
    from types import SimpleNamespace

    from backend import prices as prices_mod
    from backend.models import Holding, Platform, PriceCache

    hx = secrets.token_hex(3).upper()
    world = SimpleNamespace(calls=[], release=threading.Event(), finished=threading.Event())

    def quick(ticker, coin_id=None):
        world.calls.append(ticker)
        return (Decimal("999"), "fake")

    def slow(ticker):
        world.calls.append(ticker)
        world.release.wait(timeout=3)
        world.finished.set()
        return (Decimal("888"), "fake")

    def broken(ticker):
        world.calls.append(ticker)
        raise RuntimeError("synthetic adapter failure")

    monkeypatch.setattr(prices_mod, "fetch_crypto_price", quick)
    for asset_type in prices_mod.PRICE_ADAPTERS:
        monkeypatch.setitem(prices_mod.PRICE_ADAPTERS, asset_type, quick)
    world.slow, world.broken = slow, broken

    plats, tickers = [], []

    def add(asset_type="other"):
        plat = Platform(name=f"zz52 price {hx} {len(plats)}", kind="brokerage")
        db_session.add(plat)
        db_session.flush()
        ticker = f"ZZ52{hx}{len(tickers)}"
        db_session.add(Holding(ticker=ticker, quantity=Decimal("1"), avg_cost=Decimal("100"),
                               currency="IDR", asset_type=asset_type, platform_id=plat.id))
        db_session.commit()
        plats.append(plat.id)
        tickers.append(ticker)
        return plat.id, ticker

    world.add = add
    world.prices = lambda ticker: db_session.query(PriceCache).filter(PriceCache.ticker == ticker).all()
    yield world
    world.release.set()
    db_session.rollback()  # a full refresh queued fake prices for every holding
    db_session.query(PriceCache).filter(PriceCache.ticker.in_(tickers)).delete()
    db_session.query(Holding).filter(Holding.ticker.in_(tickers)).delete()
    db_session.query(Platform).filter(Platform.id.in_(plats)).delete()
    db_session.commit()


def test_refresh_is_limited_to_the_given_platforms(db_session, price_world):
    from backend.prices import refresh_all_prices

    plat_a, a = price_world.add()
    _, b = price_world.add()
    assert refresh_all_prices(db_session, force=True, platform_ids=[plat_a]) == {
        "refreshed": 1, "skipped": 0, "failed": 0}
    assert price_world.calls == [a]

    price_world.calls.clear()
    refresh_all_prices(db_session, force=True)
    assert {a, b} <= set(price_world.calls)


def test_another_persons_manual_price_does_not_stop_my_refresh(db_session, price_world):
    import secrets

    from backend.models import Platform, PriceCache
    from backend.prices import refresh_all_prices
    from backend.tests.leak_fixture import purge

    plat, ticker = price_world.add()
    owner = db_session.get(Platform, plat).owner_user_id
    other = db_session.execute(text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
                               {"u": f"zz52_{secrets.token_hex(4)}"}).scalar_one()
    try:
        db_session.add(PriceCache(ticker=ticker, price=Decimal("5"), currency="IDR", source="manual", owner_user_id=other))
        db_session.commit()
        assert refresh_all_prices(db_session, platform_ids=[plat])["refreshed"] == 1
        db_session.commit()  # or the fetched row stays pending and outlives the delete below
        # My own manual price still counts as fresh.
        db_session.query(PriceCache).filter(PriceCache.ticker == ticker).delete()
        db_session.add(PriceCache(ticker=ticker, price=Decimal("5"), currency="IDR", source="manual", owner_user_id=owner))
        db_session.commit()
        assert refresh_all_prices(db_session, platform_ids=[plat])["skipped"] == 1
    finally:
        db_session.rollback()
        db_session.query(PriceCache).filter(PriceCache.ticker == ticker).delete()
        db_session.commit()
        purge([other])


def test_refresh_without_holdings_calls_nothing(db_session, price_world):
    from backend.prices import refresh_all_prices

    price_world.add()
    assert refresh_all_prices(db_session, force=True, platform_ids=[], budget=5) == {
        "refreshed": 0, "skipped": 0, "failed": 0}
    assert price_world.calls == []


def test_refresh_stops_waiting_at_the_budget(db_session, price_world, monkeypatch):
    import time

    from backend import prices as prices_mod

    monkeypatch.setitem(prices_mod.PRICE_ADAPTERS, "idx_stock", price_world.slow)
    plat_quick, quick = price_world.add()
    plat_slow, slow = price_world.add("idx_stock")

    started = time.monotonic()
    out = prices_mod.refresh_all_prices(db_session, force=True, platform_ids=[plat_slow, plat_quick], budget=0.5)
    assert time.monotonic() - started < 2
    assert out == {"refreshed": 1, "skipped": 0, "failed": 1}

    price_world.release.set()
    assert price_world.finished.wait(timeout=3)
    db_session.flush()
    assert [r.price for r in price_world.prices(quick)] == [Decimal("999")]
    assert price_world.prices(slow) == []  # the late answer is dropped


def test_a_raising_adapter_stops_nothing(db_session, price_world, monkeypatch):
    from backend import prices as prices_mod

    monkeypatch.setitem(prices_mod.PRICE_ADAPTERS, "idx_stock", price_world.broken)
    plat_broken, _ = price_world.add("idx_stock")
    plat_quick, _ = price_world.add()
    assert prices_mod.refresh_all_prices(
        db_session, force=True, platform_ids=[plat_broken, plat_quick], budget=5,
    ) == {"refreshed": 1, "skipped": 0, "failed": 1}


def test_routes_fetch_nothing_for_another_users_tickers(authed, price_world):
    import secrets

    from backend import users
    from backend.db import engine
    from backend.tests.leak_fixture import purge

    price_world.add()  # the admin's ticker has no cached price, so it is due
    with engine.begin() as c:
        uid = c.execute(text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
                        {"u": f"zz52_{secrets.token_hex(4)}"}).scalar_one()
    try:
        headers = {"X-Monai-Session": users.create_session(uid, False)[0]}
        assert authed.get("/investments/summary", headers=headers).status_code == 200
        r = authed.post("/prices/refresh", headers=headers)
        assert r.json() == {"refreshed": 0, "skipped": 0, "failed": 0}
        assert price_world.calls == []
    finally:
        purge([uid])


def test_summary_answers_with_the_cached_price_when_a_source_hangs(authed, db_session, price_world, monkeypatch):
    import time
    from datetime import datetime, timedelta, timezone

    from backend import main, prices as prices_mod
    from backend.models import PriceCache

    monkeypatch.setitem(prices_mod.PRICE_ADAPTERS, "idx_stock", price_world.slow)
    monkeypatch.setattr(main, "PRICE_PAGE_BUDGET", 0.5)
    plat, ticker = price_world.add("idx_stock")
    db_session.add(PriceCache(ticker=ticker, price=Decimal("123"), currency="IDR", source="yfinance",
                              fetched_at=datetime.now(timezone.utc) - timedelta(days=30)))
    db_session.commit()

    for url in ("/investments/summary", f"/platforms/{plat}/detail"):
        started = time.monotonic()
        r = authed.get(url)
        assert time.monotonic() - started < 2.5, url
        assert r.status_code == 200, r.text
        groups = r.json().get("groups", [r.json()])
        row = next(h for g in groups for h in g["holdings"] if h["ticker"] == ticker)
        assert (row["current_price"], row["is_stale"]) == (123, True), url
