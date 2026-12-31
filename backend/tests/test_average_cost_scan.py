"""
Characterization of the average-cost ledger scan: exact Decimals, digit for digit.

Every ledger runs through both readers: `_realized_for_position` (read-only, used by the
summary) and `recompute_holding_from_events` (writes the holding). They agree on realized
P&L and dividends everywhere. They differ only by design, and both sides are pinned:
  * only recompute reports quantity and average cost, and only it writes the holding;
  * only the read-only one reports an average cost in the position's own currency, and that
    is None without a holding row, with a foreign event, or when the row's quantity is not
    the ledger's;
  * on a missing rate each returns None for everything it reports, and recompute leaves an
    existing holding untouched and creates none.

Synthetic values only; nothing is committed. The FX rate is stubbed by date, so no network.
"""

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import null

from backend import portfolio
from backend.models import Holding, Platform, PortfolioEvent

T = "ZZSCAN"
RATES = {1: Decimal("15000.5"), 2: Decimal("16250.25"), 3: Decimal("14999.123456")}  # by day; others have none


def _rate(base, quote, as_of, db):
    assert quote == "IDR"
    return Decimal("1") if base == "IDR" else RATES.get(as_of.day)


@pytest.fixture()
def db(monkeypatch):
    from backend.db import SessionLocal
    monkeypatch.setattr(portfolio.fx, "get_rate", _rate)
    with SessionLocal() as session:
        yield session
        session.rollback()


def _seed(db, events, holding=None) -> int:
    """events: (day, type, quantity, price[, currency[, fee, fee_kind]]), inserted in this order."""
    plat = Platform(name="zz-scan", kind="brokerage")
    db.add(plat)
    db.flush()
    for day, kind, qty, price, *rest in events:
        ccy, fee, fee_kind = (*rest, *("IDR", None, None)[len(rest):])
        db.add(PortfolioEvent(  # null(): a plain None would take the column's IDR default
            date=dt.date(1996, 1, day), ticker=T, event_type=kind, quantity=Decimal(qty), price=Decimal(price),
            platform_id=plat.id, currency=ccy or null(), fee=Decimal(fee) if fee else None, fee_kind=fee_kind,
        ))
        db.flush()  # ids follow the list order
    if holding is not None:
        db.add(Holding(ticker=T, platform_id=plat.id, **holding))
        db.flush()
    db.expire_all()  # read back at stored precision
    return plat.id


def _holding(db, plat):
    db.flush()
    db.expire_all()
    return db.query(Holding).filter_by(ticker=T, platform_id=plat).one_or_none()


def _s(value):
    return None if value is None else str(value)


def _both(db, plat) -> tuple:
    """(quantity, avg cost, cost basis, realized, dividends, native avg cost), as exact strings."""
    before = portfolio._realized_for_position(db, T, plat)
    had_row = _holding(db, plat) is not None
    wrote = portfolio.recompute_holding_from_events(db, T, plat)
    assert set(wrote) == {"ticker", "quantity", "avg_cost", "realized_pnl", "dividend_total"}
    row = _holding(db, plat)
    after = portfolio._realized_for_position(db, T, plat)
    for read in (before, after):  # the two scans agree, to the digit
        assert _s(read["realized_pnl"]) == _s(wrote["realized_pnl"])
        assert _s(read["dividend_total"]) == _s(wrote["dividend_total"])
    if not had_row:
        assert before["native_avg_cost"] is None  # no holding, no own-currency cost
    assert row.quantity == wrote["quantity"]
    assert row.avg_cost == wrote["avg_cost"].quantize(row.avg_cost)
    return tuple(_s(v) for v in (
        wrote["quantity"], wrote["avg_cost"], wrote["quantity"] * wrote["avg_cost"],
        wrote["realized_pnl"], wrote["dividend_total"], after["native_avg_cost"],
    ))


LEDGERS = {
    "no_events": [],
    "buys": [(1, "buy", "3", "10.1"), (2, "buy", "4", "11.37")],
    "partial_sell": [(1, "buy", "3", "10"), (2, "buy", "4", "11"), (3, "sell", "2.5", "13.7")],
    "sell_then_buy": [(1, "buy", "3", "10"), (1, "buy", "4", "11"), (2, "sell", "2", "9"), (3, "buy", "1", "20")],
    "full_sell": [(1, "buy", "3", "10"), (2, "buy", "4", "11"), (3, "sell", "7", "12.5")],
    "oversell": [(1, "buy", "3", "10"), (2, "sell", "5", "12")],
    "negative_then_buy": [(1, "sell", "5", "12"), (2, "buy", "3", "10"), (3, "buy", "4", "11")],
    "coin_fee": [(1, "buy", "1.998", "100", "IDR", "0.002", "coin"), (2, "sell", "0.7007", "130", "IDR", "0.0007", "coin")],
    "cash_fee": [(1, "buy", "3", "100", "IDR", "1.25", "cash"), (2, "sell", "1", "130", "IDR", "0.75", "cash")],
    "dividend": [(1, "buy", "3", "100"), (2, "dividend", "1", "12.34"), (3, "sell", "1", "90")],
    "deposit": [(1, "deposit", "100", "1", "USD"), (2, "deposit", "50", "1", "USD"), (3, "sell", "30", "1", "USD")],
    # inserted out of date order; the three on day 2 replay in insertion order
    "same_day": [(2, "buy", "3", "10"), (2, "sell", "2", "15"), (2, "buy", "4", "11"), (1, "buy", "1", "7")],
    "usd": [(1, "buy", "3", "10.1", "USD", "0.35", "cash"), (2, "buy", "4", "11.37", "USD", "0.001", "coin"),
            (2, "dividend", "1", "2.5", "USD"), (3, "sell", "2.5", "13.7", "USD", "0.2", "cash")],
    "currency_omitted": [(1, "buy", "3", "10", "USD"), (2, "buy", "4", "11", None)],  # the first event's
    "mixed_currency": [(1, "buy", "3", "10", "USD"), (2, "buy", "3", "150000", "IDR")],
}

# (quantity, avg cost, cost basis, realized, dividends, native avg cost); trailing zeros count
PINNED = {
    "no_events": ("0", "0", "0", "0", "0", None),
    "buys": ("7.00000000", "10.82571428571428571428571429", "75.78000000000000000000000003",
        "0", "0", "10.82571428571428571428571429"),
    "partial_sell": ("4.50000000", "10.57142857142857142857142857", "47.57142857142857142857142856",
        "7.821428571428571428571428575", "0", "10.57142857142857142857142857"),
    "sell_then_buy": ("6.00000000", "12.14285714285714285714285714", "72.85714285714285714285714284",
        "-3.142857142857142857142857140", "0", "12.14285714285714285714285714"),
    "full_sell": ("0E-8", "0", "0E-8", "13.50000000000000000000000001", "0", None),
    "oversell": ("-2.00000000", "0", "-0E-8", "10.00000000000000000000", "0", None),
    "negative_then_buy": ("2.00000000", "37.000000000000", "74.00000000000000000000",
        "60.00000000000000000000", "0", "37.000000000000"),
    "coin_fee": ("1.29730000", "100.1001001001001001001001001", "129.8598598598598598598598599",
        "20.85985985985985985985985986", "0", "100.1001001001001001001001001"),
    "cash_fee": ("2.00000000", "100.4166666666666666666666666", "200.8333333333333333333333332",
        "28.83333333333333333333333330", "0", "100.4166666666666666666666666"),
    "dividend": ("2.00000000", "100.000000000000", "200.00000000000000000000",
        "2.34000000000000000000", "12.34000000000000000000", "100.000000000000"),
    "deposit": ("120.00000000", "15417.08333333333333333333333", "1850050.000000000000000000000",
        "-12538.79631999999999999999990", "0", "1.000000000000"),
    "same_day": ("6.00000000", "10.41666666666666666666666667", "62.50000000000000000000000002",
        "11.50000000000000000000", "0", "10.41666666666666666666666667"),
    "usd": ("4.50000000", "171287.3514775000000", "770793.081648750000000000000",
        "123127.3999830500000000000000", "40625.6250000000000000000000", "10.87733857142857142857142857"),
    "currency_omitted": ("7.00000000", "166432.2857142857142857142857", "1165026.000000000000000000000",
        "0", "0", "10.57142857142857142857142857"),
    "mixed_currency": ("6.00000000", "150002.5000000000000", "900015.000000000000000000000", "0", "0", None),
    "bond": ("1000000.00000000", "1.000000000000", "1000000.00000000000000000000",
        "9375.00000000000000000000", "9375.00000000000000000000", "1.000000000000"),
    "fallback": ("3.00000000", "150005.0000000000000", "450015.000000000000000000000", "0", "0", "10.000000000000"),
}


@pytest.mark.parametrize("name", LEDGERS)
def test_both_scans_exact(db, name):
    assert _both(db, _seed(db, LEDGERS[name])) == PINNED[name]


def test_bond_coupons_leave_position_and_terms_alone(db):
    terms = {"coupon_rate": Decimal("6.25"), "coupon_floating": False, "coupon_day": 10,
             "maturity_date": dt.date(1999, 1, 10), "coupon_tax_pct": Decimal("10.00")}
    plat = _seed(db, [(1, "buy", "1000000", "1"), (2, "dividend", "1", "4687.5"), (3, "dividend", "1", "4687.5")],
                 dict(quantity=Decimal("1000000"), avg_cost=Decimal("1"), currency="IDR", asset_type="bond", **terms))
    assert _both(db, plat) == PINNED["bond"]
    row = _holding(db, plat)
    assert row.asset_type == "bond" and {k: getattr(row, k) for k in terms} == terms


def test_holding_currency_is_the_fallback_and_an_edited_quantity_hides_native_cost(db):
    plat = _seed(db, [(1, "buy", "3", "10", None)],
                 dict(quantity=Decimal("9"), avg_cost=Decimal("1"), currency="USD"))
    assert portfolio._realized_for_position(db, T, plat)["native_avg_cost"] is None  # row says 9, ledger 3
    assert _both(db, plat) == PINNED["fallback"]


@pytest.mark.parametrize("held", [True, False])
def test_missing_rate(db, held):
    plat = _seed(db, [(1, "buy", "3", "10", "USD"), (9, "sell", "1", "12", "USD")],
                 dict(quantity=Decimal("3"), avg_cost=Decimal("77"), currency="USD") if held else None)
    assert portfolio._realized_for_position(db, T, plat) == {
        "realized_pnl": None, "dividend_total": None, "native_avg_cost": None}
    assert portfolio.recompute_holding_from_events(db, T, plat) == {
        "ticker": T, "quantity": None, "avg_cost": None, "realized_pnl": None, "dividend_total": None}
    row = _holding(db, plat)
    assert (row.quantity, row.avg_cost) == (3, 77) if held else row is None
