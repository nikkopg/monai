"""
Scheduler tests (Wave 0 RED target) — filled in by Plan 06.

  - test_snapshot_writes_one_row_per_holding — snapshot_all_holdings writes one
    portfolio_value_history row per holding for today with market_value =
    price × quantity and cost_basis = avg_cost × quantity.
  - test_snapshot_job_partial_failure_tolerant — the daily APScheduler snapshot
    job records what it can and tolerates a per-ticker fetch failure (does not
    abort the whole run) when writing portfolio_value_history rows.
  - test_snapshot_no_duplicate_same_day — running the snapshot twice for the
    same day does not create duplicate (snapshot_date, ticker) rows.

DB-touching stubs reuse module-level db_available / db_session fixtures (mirrors
test_portfolio.py) so they degrade to a skip when Postgres is down.
"""

import datetime as _dt
import random
from decimal import Decimal

import pytest
from sqlalchemy import text


# ---------------------------------------------------------------------------
# DB fixture — skip if Postgres not available (mirrors test_portfolio.py)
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
    """Return a live SQLAlchemy session; roll back after each test."""
    from backend.db import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _random_ticker() -> str:
    return f"TSTSCH{random.randint(100000, 999999)}"


def _add_holding(db, ticker, quantity, avg_cost, asset_type="other"):
    from backend.models import Holding, Platform
    # platform_id is NOT NULL since quick 260711-rb2 — get-or-create one test platform.
    plat = db.query(Platform).filter(Platform.name == "TestSchedulerPlatform").first()
    if plat is None:
        plat = Platform(name="TestSchedulerPlatform", kind="test")
        db.add(plat)
        db.flush()
    h = Holding(
        ticker=ticker,
        quantity=Decimal(str(quantity)),
        avg_cost=Decimal(str(avg_cost)),
        currency="IDR",
        asset_type=asset_type,
        platform_id=plat.id,
    )
    db.add(h)
    db.commit()
    return h


def _set_price(db, ticker, price, source="manual"):
    from backend.models import PriceCache
    db.add(
        PriceCache(
            ticker=ticker,
            price=Decimal(str(price)),
            currency="IDR",
            source=source,
            fetched_at=_dt.datetime.now(_dt.timezone.utc),
        )
    )
    db.commit()


def _history_rows(db, ticker):
    from backend.models import PortfolioValueHistory
    return (
        db.query(PortfolioValueHistory)
        .filter(PortfolioValueHistory.ticker == ticker)
        .filter(PortfolioValueHistory.snapshot_date == _dt.date.today())
        .all()
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_snapshot_writes_one_row_per_holding(db_session):
    from backend.portfolio import snapshot_all_holdings

    ticker = _random_ticker()
    _add_holding(db_session, ticker, quantity=3, avg_cost=100)
    _set_price(db_session, ticker, price=150)

    snapshot_all_holdings(db_session)
    db_session.commit()

    rows = _history_rows(db_session, ticker)
    assert len(rows) == 1
    row = rows[0]
    assert row.snapshot_date == _dt.date.today()
    assert row.quantity == Decimal("3")
    assert row.market_value == Decimal("450.00")   # 150 × 3
    assert row.cost_basis == Decimal("300.00")     # 100 × 3
    assert row.currency == "IDR"


def test_snapshot_job_partial_failure_tolerant(db_session, monkeypatch):
    """One ticker's price refresh raising must not abort the whole snapshot:
    the other holdings still get portfolio_value_history rows."""
    from backend import prices, portfolio

    good = _random_ticker()
    bad = _random_ticker()
    _add_holding(db_session, good, quantity=2, avg_cost=50)
    _add_holding(db_session, bad, quantity=1, avg_cost=10)
    _set_price(db_session, good, price=75)
    _set_price(db_session, bad, price=20)

    # Make snapshotting the "bad" ticker raise, mirroring a per-holding failure.
    orig_row = portfolio._latest_price

    def flaky(db, ticker, owner_user_id):
        if ticker == bad:
            raise RuntimeError("boom")
        return orig_row(db, ticker, owner_user_id)

    monkeypatch.setattr(portfolio, "_latest_price", flaky)

    # Must not raise despite the bad ticker exploding mid-loop.
    portfolio.snapshot_all_holdings(db_session)
    db_session.commit()

    assert len(_history_rows(db_session, good)) == 1     # good one survived
    assert len(_history_rows(db_session, bad)) == 0      # bad one skipped, no abort


def test_snapshot_no_duplicate_same_day(db_session):
    from backend.portfolio import snapshot_all_holdings

    ticker = _random_ticker()
    _add_holding(db_session, ticker, quantity=1, avg_cost=100)
    _set_price(db_session, ticker, price=100)

    snapshot_all_holdings(db_session)
    db_session.commit()
    snapshot_all_holdings(db_session)   # second run, same day
    db_session.commit()

    assert len(_history_rows(db_session, ticker)) == 1


def test_build_scheduler_registers_daily_job():
    from backend.scheduler import build_scheduler

    scheduler = build_scheduler()
    job = scheduler.get_job("daily_portfolio_snapshot")
    assert job is not None
    assert job.misfire_grace_time == 3600
    assert job.coalesce is True
    assert job.max_instances == 1


def test_snapshot_job_runs_once_at_boot():
    # The app is often off at 01:00; a missed day is never backfilled.
    from backend.scheduler import build_scheduler

    job = build_scheduler().get_job("daily_portfolio_snapshot")
    assert getattr(job, "next_run_time", None) is not None


def test_refresh_today_snapshot_rewrites_changed_position(db_session):
    from backend.models import Holding, PortfolioValueHistory
    from backend.scheduler import refresh_today_snapshot_job
    from backend.users import admin_user_id

    ticker = _random_ticker()
    h = _add_holding(db_session, ticker, quantity=1, avg_cost=100)
    _set_price(db_session, ticker, price=150)
    db_session.add(PortfolioValueHistory(snapshot_date=_dt.date.today(), ticker=ticker, platform_id=h.platform_id,
                                         quantity=1, market_value=150, cost_basis=100, currency="IDR"))
    db_session.query(Holding).filter(Holding.id == h.id).update({"quantity": Decimal("3")})
    db_session.commit()

    refresh_today_snapshot_job(admin_user_id())   # e.g. after a buy of 2 more

    db_session.expire_all()
    rows = _history_rows(db_session, ticker)
    assert [(r.quantity, r.market_value) for r in rows] == [(Decimal("3"), Decimal("450.00"))]


def test_build_scheduler_registers_purge_job():
    from backend.scheduler import build_scheduler

    scheduler = build_scheduler()
    job = scheduler.get_job("daily_attachment_purge")
    assert job is not None
    assert job.misfire_grace_time == 3600
    assert job.coalesce is True
    assert job.max_instances == 1
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("3", "0")
    assert str(job.trigger.timezone) == "Asia/Jakarta"
    assert scheduler.get_job("daily_portfolio_snapshot") is not None


def test_snapshot_records_both_platforms_for_shared_ticker(db_session):
    """Gap B: a ticker held on TWO platforms produces TWO snapshot rows in one
    run — the value-history key is (snapshot_date, ticker, platform_id), so the
    second platform is no longer silently skipped."""
    from backend.portfolio import snapshot_all_holdings
    from backend.models import Holding, Platform, PortfolioValueHistory

    ticker = _random_ticker()
    plats = []
    for _ in range(2):
        p = Platform(name=f"SnapPlat{random.randint(100000, 999999)}", kind="test")
        db_session.add(p)
        db_session.flush()
        plats.append(p.id)
    for pid in plats:
        db_session.add(Holding(ticker=ticker, quantity=Decimal("2"), avg_cost=Decimal("100"),
                               currency="IDR", asset_type="crypto", platform_id=pid))
    db_session.commit()
    _set_price(db_session, ticker, price=150)  # price is shared per ticker

    try:
        snapshot_all_holdings(db_session)
        db_session.commit()
        rows = _history_rows(db_session, ticker)
        assert len(rows) == 2, "shared ticker on two platforms must snapshot both positions"
        assert {r.platform_id for r in rows} == set(plats)
    finally:
        db_session.query(PortfolioValueHistory).filter(PortfolioValueHistory.ticker == ticker).delete()
        db_session.query(Holding).filter(Holding.ticker == ticker).delete()
        db_session.commit()
        for pid in plats:
            p = db_session.get(Platform, pid)
            if p:
                db_session.delete(p)
        db_session.commit()


# ---------------------------------------------------------------------------
# daily_fx_warm (Phase 42-05, D-23). Synthetic 1902 dates; today pinned 1902-05-14.
# ---------------------------------------------------------------------------

_WARM_TODAY = _dt.date(1902, 5, 14)


@pytest.fixture()
def fx_warm_env(db_available, monkeypatch):
    """Pins Jakarta today, counts httpx.get calls, cleans 1902 USD->IDR rows."""
    import httpx
    from backend import fx
    from backend.db import SessionLocal

    def _clean():
        s = SessionLocal()
        try:
            s.execute(text(
                "DELETE FROM fx_rate_cache WHERE rate_date BETWEEN '1902-01-01' AND '1902-12-31' "
                "AND base_currency = 'USD' AND quote_currency = 'IDR'"
            ))
            s.commit()
        finally:
            s.close()

    _clean()
    monkeypatch.setattr(fx, "_jakarta_today", lambda: _WARM_TODAY)
    env = {"calls": [], "behaviour": None}

    def _get(url, params=None, **kw):
        env["calls"].append((url, params))
        return env["behaviour"](url, params)

    monkeypatch.setattr(httpx, "get", _get)
    yield env
    _clean()


def _range_resp(rates: dict):
    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"base": "USD", "rates": {d: {"IDR": v} for d, v in rates.items()}}

    return _R()


def _warm_rows():
    from backend.db import SessionLocal

    s = SessionLocal()
    try:
        return [tuple(r) for r in s.execute(text(
            "SELECT rate_date, rate_effective_date, source FROM fx_rate_cache "
            "WHERE rate_date BETWEEN '1902-01-01' AND '1902-12-31' "
            "AND base_currency = 'USD' AND quote_currency = 'IDR' ORDER BY rate_date"
        ))]
    finally:
        s.close()


def test_build_scheduler_registers_fx_warm_job():
    from backend.scheduler import build_scheduler

    scheduler = build_scheduler()
    job = scheduler.get_job("daily_fx_warm")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("0", "30")
    assert str(job.trigger.timezone) == "Asia/Jakarta"
    assert job.misfire_grace_time == 3600
    assert job.coalesce is True
    assert job.max_instances == 1
    assert scheduler.get_job("daily_portfolio_snapshot") is not None
    assert scheduler.get_job("daily_attachment_purge") is not None


def test_build_scheduler_registers_bond_proposals_job():
    from backend.scheduler import build_scheduler

    scheduler = build_scheduler()
    job = scheduler.get_job("daily_bond_proposals")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("6", "0")
    assert str(job.trigger.timezone) == "Asia/Jakarta"
    assert (job.misfire_grace_time, job.coalesce, job.max_instances) == (3600, True, 1)
    for other in ("daily_fx_warm", "daily_portfolio_snapshot", "daily_attachment_purge"):
        assert scheduler.get_job(other) is not None


def test_fx_warm_job_fills_window_with_one_range_call(fx_warm_env):
    from backend.scheduler import daily_fx_warm_job

    fx_warm_env["behaviour"] = lambda u, p: _range_resp(
        {"1902-05-05": 16000, "1902-05-06": 16010, "1902-05-13": 16050.5, "1902-05-14": 16060}
    )
    daily_fx_warm_job()

    assert len(fx_warm_env["calls"]) == 1
    url, params = fx_warm_env["calls"][0]
    assert url.endswith("/v1/1902-05-06..1902-05-13")
    assert params == {"base": "USD", "symbols": "IDR"}
    assert _warm_rows() == [
        (_dt.date(1902, 5, 5), _dt.date(1902, 5, 5), "frankfurter"),
        (_dt.date(1902, 5, 6), _dt.date(1902, 5, 6), "frankfurter"),
        (_dt.date(1902, 5, 13), _dt.date(1902, 5, 13), "frankfurter"),
    ]


def test_fx_warm_job_covered_makes_no_call(fx_warm_env):
    from backend.db import SessionLocal
    from backend.scheduler import daily_fx_warm_job

    s = SessionLocal()
    try:
        s.execute(text(
            "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source, fetched_at) "
            "VALUES ('1902-05-13', 'USD', 'IDR', 16000, 'frankfurter', now())"
        ))
        s.commit()
    finally:
        s.close()

    daily_fx_warm_job()
    assert fx_warm_env["calls"] == []


def test_fx_warm_job_vendor_failure_does_not_raise(fx_warm_env, caplog):
    import httpx
    import logging
    from backend.scheduler import daily_fx_warm_job

    def _boom(u, p):
        raise httpx.ConnectError("down")

    fx_warm_env["behaviour"] = _boom
    with caplog.at_level(logging.WARNING):
        daily_fx_warm_job()  # must not raise

    assert _warm_rows() == []
    assert any("fx warm" in r.getMessage().lower() for r in caplog.records)
