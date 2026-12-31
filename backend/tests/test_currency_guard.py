"""GUARD-01: no backend total may add dollars to rupiah (Phase 43).

This file was committed RED first (D-01), before any conversion code: it is the
contract every later Phase 43 plan turns green slice by slice. Every value is
synthetic (ZZ43 / zz43- names, 1995 dates, round rates); expected figures are
computed here from the seeded numbers, never copied from a real database.

Three layers:
  1. Static: every SQL SUM( / AVG( in backend/*.py reads amount_idr, or is in
     ALLOW with a one-line reason. A failure prints file:line for each stray
     site; an ALLOW entry that no longer matches anything also fails, so the
     list cannot go stale. Fix the SQL, or add an ALLOW entry with a reason.
  2. Classification: every read tool is MONEY or NON_MONEY, and every MONEY
     tool has a test_money_<name> function below.
  3. Behavioural: seed IDR + USD liquid accounts in monai_test, call each
     MONEY tool, and compare with the IDR figure derived here.

The FX adapters are stubbed in every fixture: this file never touches the
network.
"""

import ast
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from backend import fx, mcp_writes, tools
from backend.db import SessionLocal
from backend.tools import READ_TOOL_NAMES

# ---------------------------------------------------------------------------
# Classification (D-03, D-20)
# ---------------------------------------------------------------------------

MONEY_TOOLS = frozenset({
    "spending_total", "income_total", "net_total", "spending_by_category",
    "spending_in_category", "spending_before_after_purchase",
    "largest_transactions", "average_daily_spending", "monthly_trend",
    "account_balances", "net_worth", "recurring_charges", "compare_periods",
    "find_transactions",
})

NON_MONEY_TOOLS = frozenset({
    "transaction_count",  # an integer count, no amounts
    "list_categories",    # the tree, no amounts
    "find_platforms",     # ids / names / kinds
    "find_accounts",      # account metadata incl. currency, no balances
})

_MCP_SURFACE = Path(__file__).with_name("mcp_tool_surface.json")

# ---------------------------------------------------------------------------
# Static layer (D-02)
# ---------------------------------------------------------------------------

# (filename, snippet) -> why a SUM/AVG without amount_idr is correct there.
ALLOW = {
    ("tools.py", "COALESCE(SUM(t.amount), 0) AS current_balance"):
        "native per-account balance, converted once at spot (D-11)",
    ("tools.py", "amount_idr IS NULL"):
        "native USD of unconverted rows, reported as USD and never added to IDR (D-05/D-06)",
    ("writes.py", "SELECT COALESCE(SUM(amount), 0) FROM transactions"):
        "balance-adjustment math is native by design",
    ("main.py", "SELECT COALESCE(SUM(amount), 0), COUNT(*) FROM transactions WHERE account_id"):
        "share preview: one account's native balance, converted once at spot like account_balances (D-14)",
    ("reconstruction.py", "COALESCE(SUM(t.amount), 0) FROM transactions t"):
        "per-account native ledger and adjustment sums, converted per account per month afterwards (D-14)",
    ("reconstruction.py", "FROM net_worth_corrections"):
        "archival corrections are IDR-only",
    ("investment_reconstruction.py", "FROM net_worth_corrections"):
        "archival corrections are IDR-only",
}

_SUM_AVG = re.compile(r"\b(?:SUM|AVG)\s*\(([^)]*)\)")


def _doc_ranges(tree: ast.AST) -> list[tuple[int, int]]:
    """(lineno, end_lineno) of every docstring expression in the module."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                out.append((first.lineno, first.end_lineno))
    return out


def _scan() -> tuple[list[str], set]:
    """Return (violations as 'file:line: text', ALLOW keys that matched)."""
    violations: list[str] = []
    used: set = set()
    for path in sorted(Path(__file__).resolve().parents[1].glob("*.py")):
        source = path.read_text()
        docs = _doc_ranges(ast.parse(source))
        for n, line in enumerate(source.splitlines(), start=1):
            if line.strip().startswith("#") or any(a <= n <= b for a, b in docs):
                continue
            for m in _SUM_AVG.finditer(line):
                if "amount_idr" in m.group(1):
                    continue
                keys = [k for k in ALLOW if k[0] == path.name and k[1] in line]
                if keys:
                    used.update(keys)
                else:
                    violations.append(f"{path.name}:{n}: {line.strip()}")
    return violations, used


def test_static_sum_avg_scan():
    violations, used = _scan()
    unused = sorted(k for k in ALLOW if k not in used)
    assert not violations and not unused, (
        "SUM/AVG sites that do not read amount_idr and are not in ALLOW:\n  "
        + "\n  ".join(violations)
        + "\nunused ALLOW entries (remove them):\n  " + "\n  ".join(map(str, unused))
    )


def test_tool_classification():
    assert not (MONEY_TOOLS & NON_MONEY_TOOLS)
    mcp_reads = {t["name"] for t in json.loads(_MCP_SURFACE.read_text())} - set(mcp_writes.WRITE_TOOLS)
    assert MONEY_TOOLS | NON_MONEY_TOOLS == set(READ_TOOL_NAMES) | mcp_reads
    missing = sorted(n for n in MONEY_TOOLS if f"test_money_{n}" not in globals())
    assert not missing, f"MONEY tools without a test_money_<name> function: {missing}"


# ---------------------------------------------------------------------------
# Seeding (D-04, D-25). Tools open their own connections, so seeds are committed
# and every fixture cleans up in finally (Pitfall 7).
# ---------------------------------------------------------------------------

D_FRI, D_SAT, D_MON = date(1995, 6, 9), date(1995, 6, 10), date(1995, 6, 12)
RATE_FRI, RATE_MON = Decimal("16000.000000"), Decimal("16100.000000")
RANGE = {"period": "custom", "start_date": "1995-06-09", "end_date": "1995-06-12"}

# Expected IDR figures, derived from the seeded numbers (Saturday uses Friday's rate).
SPEND = Decimal("50000.00") + Decimal("12.50") * RATE_FRI + Decimal("10.00") * RATE_FRI
INCOME = Decimal("100000.00") + Decimal("5.00") * RATE_MON
NET = INCOME - SPEND
NATIVE_SUM = Decimal("50000.00") + Decimal("12.50") + Decimal("10.00")  # dollars read as rupiah


def _stub_fx(monkeypatch, live=None, ranges=None):
    """Network-free adapters. live: USD->IDR spot Decimal or None; ranges: {date: Decimal} or None."""
    def _live(base, quote, as_of):
        if live is None or (base, quote) != ("USD", "IDR"):
            return None
        return (live, "test", as_of)

    def _range(base, quote, start, end):
        if not ranges or (base, quote) != ("USD", "IDR"):
            return None
        pts = sorted((d, r) for d, r in ranges.items() if start <= d <= end)
        return pts or None

    monkeypatch.setitem(fx.FX_ADAPTERS, "frankfurter", _live)
    monkeypatch.setitem(fx.FX_RANGE_ADAPTERS, "frankfurter", _range)


def _clean() -> None:
    s = SessionLocal()
    try:
        s.execute(text("DELETE FROM portfolio_events WHERE ticker = 'ZZ43T'"))
        s.execute(text(
            "DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE name LIKE 'ZZ43 %')"))
        s.execute(text("DELETE FROM accounts WHERE name LIKE 'ZZ43 %'"))
        s.execute(text("DELETE FROM net_worth_corrections WHERE orig_account LIKE 'ZZ43 %'"))
        s.execute(text("DELETE FROM categories WHERE name LIKE 'zz43-%'"))
        s.execute(text("DELETE FROM platforms WHERE name LIKE 'ZZ43 %'"))
        s.execute(text(
            "DELETE FROM fx_rate_cache WHERE base_currency = 'USD' AND quote_currency = 'IDR' "
            "AND rate_date BETWEEN '1995-01-01' AND '1996-12-31'"))
        s.commit()
    finally:
        s.close()


def _seed_flows() -> dict:
    """Insert the ZZ43 accounts, category, transactions and cache rows; return ids."""
    s = SessionLocal()
    try:
        cat = s.execute(text(
            "INSERT INTO categories (name, parent_id, kind, is_system) "
            "VALUES ('zz43-Guard', NULL, 'expense', false) RETURNING id")).scalar()
        acc = {
            c: s.execute(text(
                "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', :c, (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) RETURNING id"),
                {"n": f"ZZ43 {c.lower()}", "c": c}).scalar()
            for c in ("IDR", "USD")
        }
        # (day, amount, currency, merchant, categorised)
        rows = [
            (D_FRI, "-50000.00", "IDR", "zz43 idr out", True),
            (D_MON, "100000.00", "IDR", "zz43 idr in", False),
            (D_FRI, "-12.50", "USD", "zz43 usd fri", True),
            (D_SAT, "-10.00", "USD", "zz43 usd sat", True),
            (D_MON, "5.00", "USD", "zz43 usd mon", False),
        ]
        for day, amt, cur, merchant, categorised in rows:
            s.execute(text(
                "INSERT INTO transactions (date, amount, currency, merchant, category, category_id, "
                "account_id, is_transfer) VALUES (:d, :a, :c, :m, :cat, :cid, :acc, false)"),
                {"d": datetime(day.year, day.month, day.day, 12), "a": amt, "c": cur, "m": merchant,
                 "cat": "zz43-Guard" if categorised else None,
                 "cid": cat if categorised else None, "acc": acc[cur]})
        for d, r in ((D_FRI, RATE_FRI), (D_MON, RATE_MON)):
            s.execute(text(
                "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source, fetched_at) "
                "VALUES (:d, 'USD', 'IDR', :r, 'frankfurter', now())"), {"d": d, "r": r})
        s.commit()
    finally:
        s.close()
    return {"cat": cat, "acc": acc}


@pytest.fixture()
def flow_env(monkeypatch):
    """Clean slate + network-free FX; seeds nothing (delta tests read a baseline first)."""
    _stub_fx(monkeypatch, ranges={})
    _clean()
    try:
        yield
    finally:
        _clean()


@pytest.fixture()
def flow_seed(flow_env):
    yield _seed_flows()


def _flow_note_text(n: int) -> str:
    """D-15 flow note, built from a seed-derived count."""
    return f"Includes {n} USD row(s), each converted at its transaction-date rate"


# flow_seed USD rows by direction: two expenses (Fri, Sat), one income (Mon).
USD_EXPENSE_ROWS, USD_INCOME_ROWS = 2, 1
IDR_ONLY = {"period": "custom", "start_date": "1995-06-20", "end_date": "1995-06-20"}


def _add_idr_row(acc_id: int, day: date, amount: str = "-7000.00", cat_id: int | None = None) -> None:
    s = SessionLocal()
    try:
        s.execute(text(
            "INSERT INTO transactions (date, amount, currency, merchant, category, category_id, account_id, "
            "is_transfer) VALUES (:d, :a, 'IDR', 'zz43 idr only', :cat, :cid, :acc, false)"),
            {"d": datetime(day.year, day.month, day.day, 12), "a": amount,
             "cat": "zz43-IdrOnly" if cat_id else None, "cid": cat_id, "acc": acc_id})
        s.commit()
    finally:
        s.close()


@pytest.fixture()
def idr_only_seed(flow_seed):
    """flow_seed plus an IDR-only day (06-20) and a category that holds only IDR rows."""
    s = SessionLocal()
    try:
        cid = s.execute(text(
            "INSERT INTO categories (name, parent_id, kind, is_system) "
            "VALUES ('zz43-IdrOnly', NULL, 'expense', false) RETURNING id")).scalar()
        s.commit()
    finally:
        s.close()
    _add_idr_row(flow_seed["acc"]["IDR"], date(1995, 6, 20))
    _add_idr_row(flow_seed["acc"]["IDR"], D_FRI, cat_id=cid)
    yield {**flow_seed, "idr_cat": cid}


# ---------------------------------------------------------------------------
# Behavioural layer: one test per MONEY tool. The IDR value is asserted before
# the currency label so a failure shows the wrong number.
# ---------------------------------------------------------------------------

def test_money_spending_total(flow_seed):
    r = tools.TOOLS["spending_total"](**RANGE)
    assert r["total"] == float(SPEND)  # HEAD adds dollars to rupiah (50022.5)
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)


def test_flow_note_absent_without_usd_rows(idr_only_seed):
    """D-15: no USD row in the total, no fx_note key, on every flow total and row list."""
    for name in ("spending_total", "income_total", "net_total", "average_daily_spending",
                 "spending_by_category", "largest_transactions"):
        assert "fx_note" not in tools.TOOLS[name](**IDR_ONLY), name
    in_cat = tools.TOOLS["spending_in_category"](category="zz43-IdrOnly", **RANGE)
    assert in_cat["total"] == 7000.0  # the IDR-only category sees no USD row of the range
    assert "fx_note" not in in_cat


def test_flow_rounds_once_per_aggregate(flow_env):
    """D-07: one ROUND over the summed IDR, not per-row rounding and not native dollars."""
    s = SessionLocal()
    try:
        acc = s.execute(text(
            "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES ('ZZ43 round usd', 'liquid', 'USD', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) "
            "RETURNING id")).scalar()
        for _ in range(3):
            s.execute(text(
                "INSERT INTO transactions (date, amount, currency, merchant, account_id, is_transfer) "
                "VALUES (:d, -0.33, 'USD', 'zz43 round', :a, false)"),
                {"d": datetime(1995, 6, 14, 12), "a": acc})
        s.execute(text(
            "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source, fetched_at) "
            "VALUES ('1995-06-14', 'USD', 'IDR', 16000.500000, 'frankfurter', now())"))
        s.commit()
    finally:
        s.close()
    r = tools.TOOLS["spending_total"](period="custom", start_date="1995-06-14", end_date="1995-06-14")
    assert r["total"] == 15840.5  # ROUND(3 * 0.33 * 16000.5) once; per-row rounding gives 15840.51
    assert r["currency"] == "IDR"


def test_money_income_total(flow_seed):
    r = tools.TOOLS["income_total"](**RANGE)
    assert r["total"] == float(INCOME)
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_INCOME_ROWS)  # the two USD expenses are not income


def test_money_net_total(flow_seed):
    r = tools.TOOLS["net_total"](**RANGE)
    assert r["net"] == float(NET)
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS + USD_INCOME_ROWS)


def test_money_average_daily_spending(flow_seed):
    r = tools.TOOLS["average_daily_spending"](**RANGE)
    assert r["days"] == 4
    assert r["total"] == float(SPEND)
    assert r["average"] == float(SPEND / 4)
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)


def test_money_spending_by_category(flow_seed):
    r = tools.TOOLS["spending_by_category"](**RANGE)
    assert dict(r["rows"])["zz43-Guard"] == float(SPEND)
    assert sum(t for _, t in r["children"]["zz43-Guard"]) == pytest.approx(float(SPEND))
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)


def test_money_spending_in_category(flow_seed):
    r = tools.TOOLS["spending_in_category"](category="zz43-Guard", **RANGE)
    assert r["total"] == float(SPEND)
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)


def test_money_largest_transactions(flow_seed):
    """D-09: ranked by IDR; USD rows also carry native amount, rate and rate date."""
    r = tools.TOOLS["largest_transactions"](limit=3, kind="expense", **RANGE)
    assert [x["amount"] for x in r["rows"]] == [
        float(Decimal("12.50") * RATE_FRI), float(Decimal("10.00") * RATE_FRI), 50000.0]
    by = {x["merchant"]: x for x in r["rows"]}
    for merchant, native in (("zz43 usd fri", 12.5), ("zz43 usd sat", 10.0)):
        row = by[merchant]
        assert row["currency"] == "USD"
        assert row["amount_native"] == native
        assert row["fx_rate"] == float(RATE_FRI)
        assert row["fx_rate_date"] == "1995-06-09"  # Saturday falls back to Friday
    assert by["zz43 idr out"]["currency"] == "IDR"
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)  # the two listed USD rows
    # Only the IDR income row is listed: no USD row listed, no note, though the range holds USD rows.
    top_income = tools.TOOLS["largest_transactions"](limit=1, kind="income", **RANGE)
    assert [x["currency"] for x in top_income["rows"]] == ["IDR"]
    assert "fx_note" not in top_income


def test_money_find_transactions(flow_seed):
    """D-20: rows keep the native signed amount and gain currency + amount_idr."""
    r = tools.TOOLS["find_transactions"](merchant="zz43", **RANGE)
    by = {x["merchant"]: x for x in r["rows"]}
    fri = by["zz43 usd fri"]
    assert fri["amount"] == -12.5
    assert fri.get("amount_idr") == float(Decimal("-12.50") * RATE_FRI)
    assert fri.get("currency") == "USD"
    for merchant in ("zz43 idr out", "zz43 idr in"):
        assert by[merchant].get("amount_idr") == by[merchant]["amount"]
    assert r.get("currency") == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS + USD_INCOME_ROWS)  # all converted: no suffix
    only_idr = tools.TOOLS["find_transactions"](merchant="zz43 idr", **RANGE)
    assert "fx_note" not in only_idr


def test_money_compare_periods(flow_seed):
    r = tools.TOOLS["compare_periods"](
        period_a="custom", a_start_date="1995-06-09", a_end_date="1995-06-10",
        period_b="custom", b_start_date="1995-06-11", b_end_date="1995-06-12")
    t = r["totals"]
    # One note per period entry: base (Fri, Sat) holds both USD expenses, current (Sun, Mon) the USD income.
    assert r["base"]["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)
    assert r["current"]["fx_note"] == _flow_note_text(USD_INCOME_ROWS)
    assert (t["spending"]["base"], t["spending"]["current"]) == (float(SPEND), 0.0)
    assert (t["income"]["base"], t["income"]["current"]) == (0.0, float(INCOME))
    assert (t["net"]["base"], t["net"]["current"]) == (-float(SPEND), float(INCOME))
    assert r["currency"] == "IDR"


@pytest.fixture()
def purchase_seed(flow_seed):
    s = SessionLocal()
    try:
        pid = s.execute(text("INSERT INTO platforms (name, kind, owner_user_id) VALUES ('ZZ43 plat', 'test', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) RETURNING id")).scalar()
        s.execute(text(
            "INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id) "
            "VALUES (:d, 'ZZ43T', 'buy', 1, 50000, :p)"), {"d": date(1995, 6, 11), "p": pid})
        s.commit()
    finally:
        s.close()
    yield flow_seed


def test_money_spending_before_after_purchase(purchase_seed):
    r = tools.TOOLS["spending_before_after_purchase"]("ZZ43T", "zz43-Guard")
    assert r["before_total"] == float(SPEND)
    assert r["after_total"] == 0.0
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(USD_EXPENSE_ROWS)  # the inner windows' rows, added up


# --- balances and net worth (D-11, D-12, D-13) -----------------------------

USD_NATIVE = Decimal("-12.50") + Decimal("-10.00") + Decimal("5.00")
IDR_NATIVE = Decimal("-50000.00") + Decimal("100000.00")
USD_PERIOD_NET = Decimal("-12.50") * RATE_FRI + Decimal("-10.00") * RATE_FRI + Decimal("5.00") * RATE_MON


def _pin(monkeypatch, day: date) -> None:
    monkeypatch.setattr(fx, "_jakarta_today", lambda: day)


def _row(rows: list, name: str) -> dict:
    return next(r for r in rows if r["name"] == name)


def test_money_account_balances(flow_seed, monkeypatch):
    spot = Decimal("16200")
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=spot, ranges={})
    r = tools.TOOLS["account_balances"]()
    usd, idr = _row(r["rows"], "ZZ43 usd"), _row(r["rows"], "ZZ43 idr")
    assert usd["current_balance"] == pytest.approx(float(USD_NATIVE * spot))
    assert usd["native_balance"] == float(USD_NATIVE)
    assert usd["currency"] == "USD"
    assert usd["fx_rate"] == float(spot)
    assert usd["fx_as_of"] == "1995-06-15"
    assert usd["fx_stale"] is False
    assert usd["period_net"] == pytest.approx(float(USD_PERIOD_NET))  # flows at transaction-date rates
    assert idr["current_balance"] == idr["native_balance"] == float(IDR_NATIVE)
    assert (idr["currency"], idr["fx_rate"], idr["fx_as_of"]) == ("IDR", 1.0, None)
    assert r["currency"] == "IDR"


def test_money_net_worth(flow_env, monkeypatch):
    spot = Decimal("16200")
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=spot, ranges={})
    before = tools.TOOLS["net_worth"]()["liquid_total"]
    _seed_flows()
    nw = tools.TOOLS["net_worth"]()
    assert nw["liquid_total"] - before == pytest.approx(float(IDR_NATIVE + USD_NATIVE * spot))
    assert nw["currency"] == "IDR"
    assert not [x for x in nw.get("fx_excluded", []) if x["name"].startswith("ZZ43")]


def test_balances_stale_rate_labelled(flow_seed, monkeypatch):
    """D-12: live fetch fails, cached rate 3 days old -> used and labelled."""
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=None, ranges={})
    usd = _row(tools.TOOLS["account_balances"]()["rows"], "ZZ43 usd")
    assert usd["current_balance"] == pytest.approx(float(USD_NATIVE * RATE_MON))
    assert usd["fx_rate"] == float(RATE_MON)
    assert usd["fx_as_of"] == "1995-06-12"
    assert usd["fx_stale"] is True
    assert usd["fx_note"] == _rate_note(RATE_MON, "12 Jun 1995", stale=True)
    assert tools.TOOLS["account_balances"]()["fx_note"] == usd["fx_note"]
    assert tools.TOOLS["net_worth"]().get("fx_note") == usd["fx_note"]


def _rate_note(rate: Decimal, day: str, stale: bool = False) -> str:
    """The D-15 string, built from fixture constants: whole IDR, 'd Mon yyyy'."""
    return f"USD converted at 1 USD = {rate:,.0f} IDR (rate of {day})" + (", stale" if stale else "")


def test_balances_live_rate_note(flow_seed, monkeypatch):
    """D-15: a live rate is named too, with no ', stale', at the live as-of date."""
    spot = Decimal("16200")
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=spot, ranges={})
    r = tools.TOOLS["account_balances"]()
    usd, idr = _row(r["rows"], "ZZ43 usd"), _row(r["rows"], "ZZ43 idr")
    assert usd["fx_note"] == _rate_note(spot, "15 Jun 1995")
    assert idr["fx_note"] is None
    assert r["fx_note"] == usd["fx_note"]
    assert tools.TOOLS["net_worth"]()["fx_note"] == usd["fx_note"]


def test_balances_rate_7_days_old_used(flow_seed, monkeypatch):
    """Edge DISP-03 boundary: a rate exactly 7 days old is used and says so; at 8 days it is left out."""
    _stub_fx(monkeypatch, live=None, ranges={})
    _pin(monkeypatch, D_MON + timedelta(days=7))
    r = tools.TOOLS["account_balances"]()
    usd = _row(r["rows"], "ZZ43 usd")
    assert usd["current_balance"] == pytest.approx(float(USD_NATIVE * RATE_MON))
    assert usd["fx_note"] == _rate_note(RATE_MON, "12 Jun 1995", stale=True)
    _pin(monkeypatch, D_MON + timedelta(days=8))
    r = tools.TOOLS["account_balances"]()
    assert _row(r["rows"], "ZZ43 usd")["current_balance"] is None
    assert _row(r["rows"], "ZZ43 usd")["fx_note"] is None  # no rate used, none named
    assert r["fx_note"] is None
    nw = tools.TOOLS["net_worth"]()
    assert [x["name"] for x in nw["fx_excluded"] if x["name"].startswith("ZZ43")] == ["ZZ43 usd"]
    assert "7 days" in nw["notice"]
    assert nw["fx_note"] is None


def _seed_platform_position(ticker: str, asset_type: str, qty: str = "40") -> None:
    s = SessionLocal()
    try:
        pid = s.execute(text("INSERT INTO platforms (name, owner_user_id) VALUES ('ZZ43 plat', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) RETURNING id")).scalar()
        s.execute(text(
            "INSERT INTO holdings (ticker, platform_id, quantity, avg_cost, currency, asset_type) "
            "VALUES (:t, :p, :q, 1, 'USD', :a)"), {"t": ticker, "p": pid, "q": qty, "a": asset_type})
        s.commit()
    finally:
        s.close()


@pytest.fixture()
def platform_position(flow_env):
    """Removes ZZ43 positions before flow_env's cleanup drops their platform."""
    yield _seed_platform_position
    s = SessionLocal()
    try:
        s.execute(text("DELETE FROM holdings WHERE platform_id IN (SELECT id FROM platforms WHERE name = 'ZZ43 plat')"))
        s.commit()
    finally:
        s.close()


def test_net_worth_names_rate_for_usd_cash_only_on_a_platform(platform_position, monkeypatch):
    """DISP-03: USD cash converted on a platform states its rate even with no USD liquid account."""
    spot = Decimal("16200")
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=spot, ranges={})
    monkeypatch.setattr(fx, "get_rate", lambda *a: spot)
    before = tools.TOOLS["net_worth"]()["investment_total"]
    platform_position("CASH", "cash")
    nw = tools.TOOLS["net_worth"]()
    assert nw["investment_total"] - before == pytest.approx(float(Decimal("40") * spot))
    assert nw["fx_note"] == _rate_note(spot, "15 Jun 1995")


def test_net_worth_values_usd_cash_on_the_date_its_note_names(platform_position, monkeypatch):
    """T-45-22: the pinned Jakarta date differs from the process date, so both lookups must use the former."""
    spot, asked = Decimal("16200"), []
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=spot, ranges={})
    monkeypatch.setattr(fx, "get_rate", lambda *a: asked.append(a[2]) or spot)
    platform_position("CASH", "cash")
    assert tools.TOOLS["net_worth"]()["fx_note"] == _rate_note(spot, "15 Jun 1995")
    assert set(asked) == {date(1995, 6, 15)}


def test_net_worth_says_when_usd_cash_has_no_rate(platform_position, monkeypatch):
    """FXR-04: USD cash with no rate is left out of the total visibly, with no rate named."""
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=None, ranges={})
    monkeypatch.setattr(fx, "get_rate", lambda *a: None)
    platform_position("CASH", "cash")
    nw = tools.TOOLS["net_worth"]()
    assert nw["fx_note"] is None
    assert "USD cash" in nw["notice"] and "left out" in nw["notice"]


def test_net_worth_names_no_rate_for_other_usd_positions(platform_position, monkeypatch):
    """Non-cash positions are priced in IDR directly: no rate was used, so none is named."""
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=Decimal("16200"), ranges={})
    platform_position("ZZ43T", "crypto")
    nw = tools.TOOLS["net_worth"]()
    assert nw["fx_note"] is None
    assert "USD cash" not in (nw["notice"] or "")


def test_balances_idr_only_no_note(flow_env, monkeypatch):
    """D-15: nothing converted, nothing said. An IDR account never carries a note."""
    _pin(monkeypatch, date(1995, 6, 15))
    s = SessionLocal()
    try:
        s.execute(text("INSERT INTO accounts (name, type, currency, owner_user_id) VALUES ('ZZ43 idr only', 'liquid', 'IDR', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1))"))
        s.commit()
    finally:
        s.close()
    r = tools.TOOLS["account_balances"]()
    assert _row(r["rows"], "ZZ43 idr only")["fx_note"] is None
    assert not [x for x in r["rows"] if x["currency"] == "USD" and x["fx_note"]]


def test_net_worth_route_returns_note(flow_seed, monkeypatch, authed):
    """GET /net-worth carries the same string the Cashflow notice shows."""
    _pin(monkeypatch, date(1995, 6, 15))
    _stub_fx(monkeypatch, live=Decimal("16200"), ranges={})
    r = authed.get("/net-worth")
    assert r.status_code == 200
    assert r.json()["fx_note"] == _rate_note(Decimal("16200"), "15 Jun 1995")


def test_balances_excluded_beyond_7_days(flow_env, monkeypatch):
    """D-12/D-13/D-21: no rate within 7 days -> left out, listed, never guessed."""
    _pin(monkeypatch, date(1995, 7, 31))
    _stub_fx(monkeypatch, live=None, ranges={})
    before = tools.TOOLS["net_worth"]()["liquid_total"]
    _seed_flows()
    usd = _row(tools.TOOLS["account_balances"]()["rows"], "ZZ43 usd")
    assert usd["current_balance"] is None
    assert usd["native_balance"] == float(USD_NATIVE)
    assert usd["fx_rate"] != 1.0
    nw = tools.TOOLS["net_worth"]()
    assert {"name": "ZZ43 usd", "native_balance": float(USD_NATIVE), "currency": "USD"} in nw.get("fx_excluded", [])
    assert nw.get("notice")
    assert nw["accounts_covered"] == nw["accounts_total"]
    assert nw["liquid_total"] - before == pytest.approx(float(IDR_NATIVE))


# --- relative-date tools (Pitfall 8) ---------------------------------------

SUB_RATES = {4: Decimal("16000.000000"), 3: Decimal("16100.000000"),
             2: Decimal("16200.000000"), 1: Decimal("16300.000000")}


def _sub_day(k: int) -> date:
    return date.today() - timedelta(days=30 * k)


def _clean_sub_rates() -> None:
    """monai_test only: clear every cache row a stray rate could hide a gap behind."""
    s = SessionLocal()
    try:
        for k in SUB_RATES:
            s.execute(text(
                "DELETE FROM fx_rate_cache WHERE base_currency = 'USD' AND quote_currency = 'IDR' "
                "AND rate_date BETWEEN :a AND :b"), {"a": _sub_day(k) - timedelta(days=7), "b": _sub_day(k)})
        s.commit()
    finally:
        s.close()


def _trend_expense() -> float:
    return sum(r["expense"] for r in tools.TOOLS["monthly_trend"]().get("rows", []))


@pytest.fixture()
def recent_seed(monkeypatch):
    _stub_fx(monkeypatch, ranges={})
    _clean()
    _clean_sub_rates()
    s = SessionLocal()
    try:
        baseline = _trend_expense()
        before_note = tools.TOOLS["monthly_trend"]().get("fx_note")
        usd_before = int(before_note.split()[1]) if before_note else 0
        for cur, name, amt in (("USD", "ZZ43 rec usd", "-9.99"), ("IDR", "ZZ43 rec idr", "-150000.00")):
            acc = s.execute(text(
                "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', :c, (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) RETURNING id"),
                {"n": name, "c": cur}).scalar()
            for k in SUB_RATES:
                d = _sub_day(k)
                s.execute(text(
                    "INSERT INTO transactions (date, amount, currency, merchant, account_id, is_transfer) "
                    "VALUES (:d, :a, :c, 'zz43-sub', :acc, false)"),
                    {"d": datetime(d.year, d.month, d.day, 9), "a": amt, "c": cur, "acc": acc})
        for k, r in SUB_RATES.items():
            s.execute(text(
                "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source, fetched_at) "
                "VALUES (:d, 'USD', 'IDR', :r, 'frankfurter', now())"), {"d": _sub_day(k), "r": r})
        s.commit()
    finally:
        s.close()
    try:
        yield {"baseline": baseline, "usd_before": usd_before}
    finally:
        _clean()
        _clean_sub_rates()


def test_money_monthly_trend(recent_seed):
    expected = 4 * Decimal("150000") + Decimal("9.99") * sum(SUB_RATES.values())
    assert _trend_expense() - recent_seed["baseline"] == pytest.approx(float(expected), abs=0.05)
    r = tools.TOOLS["monthly_trend"]()
    assert r["currency"] == "IDR"
    assert r["fx_note"] == _flow_note_text(recent_seed["usd_before"] + len(SUB_RATES))


def test_money_recurring_charges(recent_seed):
    """D-10: grouped by currency first; USD group carries native + IDR typical amounts."""
    r = tools.TOOLS["recurring_charges"](months=24, limit=50)
    groups = [g for g in r["groups"] if g["label"] == "zz43-sub"]
    assert len(groups) == 2
    # The note counts the USD rows behind the groups it reports, not rows it merely read.
    n_usd = sum(g["occurrences"] for g in r["groups"] if g.get("currency") == "USD")
    assert n_usd >= len(SUB_RATES)
    assert r["fx_note"] == _flow_note_text(n_usd)
    assert not any("_usd_rows" in g for g in r["groups"])
    first = tools.TOOLS["recurring_charges"](months=24, limit=1)
    n_first = first["groups"][0]["occurrences"] if first["groups"][0].get("currency") == "USD" else 0
    assert first.get("fx_note") == _flow_note_text(n_first)
    usd = next(g for g in groups if g.get("currency") == "USD")
    idr = next(g for g in groups if g.get("currency") == "IDR")
    mid = sorted(Decimal("9.99") * v for v in SUB_RATES.values())
    median = float((mid[1] + mid[2]) / 2)
    assert usd["typical_amount"] == 9.99
    assert usd["typical_amount_idr"] == pytest.approx(median)
    assert usd["est_monthly"] == pytest.approx(median)
    assert usd["occurrences"] == 4
    assert idr["typical_amount"] == 150000.0
    assert r["currency"] == "IDR"


# --- missing-rate policy (D-06) --------------------------------------------

_ARGS = {
    "spending_total": RANGE, "income_total": RANGE, "net_total": RANGE,
    "spending_by_category": RANGE, "largest_transactions": RANGE,
    "average_daily_spending": RANGE,
    "spending_in_category": {"category": "zz43-Guard", **RANGE},
    "compare_periods": {
        "period_a": "custom", "a_start_date": "1995-06-09", "a_end_date": "1995-06-10",
        "period_b": "custom", "b_start_date": "1995-06-11", "b_end_date": "1995-06-12"},
}


def _delete_rate(day: date) -> None:
    s = SessionLocal()
    try:
        s.execute(text(
            "DELETE FROM fx_rate_cache WHERE base_currency = 'USD' AND quote_currency = 'IDR' "
            "AND rate_date = :d"), {"d": day})
        s.commit()
    finally:
        s.close()


@pytest.mark.parametrize("name", list(_ARGS))
def test_flow_refuses_on_missing_rate(flow_seed, name):
    """Chat / MCP never return a short total: exactly {tool, error}, naming the date, no amounts."""
    _delete_rate(D_FRI)  # Friday and Saturday USD rows lose their rate
    r = tools.TOOLS[name](**_ARGS[name])
    assert set(r) == {"tool", "error"}
    assert r["tool"] == name
    assert "1995-06-09" in r["error"]


@pytest.mark.parametrize("name", ["monthly_trend", "recurring_charges"])
def test_relative_tools_refuse_on_missing_rate(recent_seed, name):
    _delete_rate(_sub_day(1))
    r = tools.TOOLS[name]()
    assert set(r) == {"tool", "error"}


def test_dashboard_partial_on_missing_rate(flow_seed, authed):
    """Dashboard keeps the IDR part and reports how many USD rows are unconverted."""
    _delete_rate(D_FRI)
    r = authed.get("/cashflow/summary", params=RANGE)
    assert r.status_code == 200
    body = r.json()
    assert body["totals"]["expense"] == 50000.0  # not 50022.5
    assert body["totals"]["income"] == float(INCOME)
    assert body["unconverted_count"] == 2
    assert body["unconverted_usd"] == float(Decimal("-12.50") + Decimal("-10.00"))
    assert body["currency"] == "IDR"


def test_dashboard_by_category_partial_on_missing_rate(flow_seed, authed):
    """Dashboard category rollup keeps the IDR part and never refuses (D-06)."""
    _delete_rate(D_FRI)
    r = authed.get("/cashflow/summary", params=RANGE)
    assert r.status_code == 200
    cat = next(c for c in r.json()["by_category"] if c["name"] == "zz43-Guard")
    assert cat["total"] == 50000.0  # the IDR row only, not 50022.5


def test_all_unconverted_category_absent_and_refused(flow_seed, authed):
    """CR-01: a category of only unconverted rows is absent on the dashboard and refused in chat, never a crash."""
    s = SessionLocal()
    try:
        cid = s.execute(text(
            "INSERT INTO categories (name, parent_id, kind, is_system) "
            "VALUES ('zz43-UsdOnly', NULL, 'expense', false) RETURNING id")).scalar()
        s.execute(text(
            "INSERT INTO transactions (date, amount, currency, merchant, category, category_id, "
            "account_id, is_transfer) VALUES (:d, '-7.00', 'USD', 'zz43 usd only', 'zz43-UsdOnly', "
            ":cid, :acc, false)"),
            {"d": datetime(1995, 6, 9, 12), "cid": cid, "acc": flow_seed["acc"]["USD"]})
        s.commit()
    finally:
        s.close()
    _delete_rate(D_FRI)
    r = authed.get("/cashflow/summary", params=RANGE)
    assert r.status_code == 200
    body = r.json()
    names = {c["name"]: c for c in body["by_category"]}
    assert "zz43-UsdOnly" not in names
    assert names["zz43-Guard"]["total"] == 50000.0
    assert body["unconverted_count"] == 3
    chat = tools.TOOLS["spending_by_category"](**RANGE)
    assert set(chat) == {"tool", "error"}
    assert chat["tool"] == "spending_by_category"


def test_find_transactions_lists_unconverted_rows(flow_seed):
    """D-20: the row listing never refuses; an unconverted row has amount_idr None."""
    _delete_rate(D_FRI)
    r = tools.TOOLS["find_transactions"](merchant="zz43", **RANGE)
    assert "error" not in r
    by = {x["merchant"]: x for x in r["rows"]}
    for merchant, native in (("zz43 usd fri", -12.5), ("zz43 usd sat", -10.0)):
        assert by[merchant]["currency"] == "USD"
        assert by[merchant]["amount"] == native
        assert by[merchant]["amount_idr"] is None
    assert by["zz43 usd mon"]["amount_idr"] == float(Decimal("5.00") * RATE_MON)
    # Three listed USD rows, two of them without an IDR value yet (exact suffix, plural verb).
    assert r["fx_note"] == _flow_note_text(3) + "; 2 have no IDR value yet"
    one = tools.TOOLS["find_transactions"](merchant="zz43 usd fri", **RANGE)
    assert one["fx_note"] == _flow_note_text(1) + "; 1 has no IDR value yet"


def test_dashboard_trend_counts_unconverted(recent_seed, authed):
    """Dashboard trend keeps the IDR part and counts the unconverted rows per month (D-06)."""
    month = _sub_day(1).isoformat()[:7]

    def trend_row() -> dict:
        r = authed.get("/cashflow/summary")
        assert r.status_code == 200
        return next(x for x in r.json()["trend"] if x["month"] == month)

    full = trend_row()
    _delete_rate(_sub_day(1))
    partial = trend_row()
    assert partial["unconverted_count"] == 1
    assert full["expense"] - partial["expense"] == pytest.approx(9.99 * float(SUB_RATES[1]), abs=0.05)


# --- net-worth history (D-14, D-15, D-16) -----------------------------------
# Each month's liquid point is the plain per-account sum of that month's records
# (recovered corrections count only before an account's first Adjustment). The
# only gaps are before the first record (pre_ledger) and a missing FX rate.

from backend import reconstruction  # noqa: E402
from backend.db import engine  # noqa: E402


def _hist_months() -> int:
    """Months back from today to cover 1995-03 (the bucket count is relative to CURRENT_DATE)."""
    t = date.today()
    return (t.year - 1995) * 12 + t.month - 3 + 1


def _hist_account(s, name: str, cur: str) -> int:
    return s.execute(text(
        "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', :c, (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)) RETURNING id"),
        {"n": name, "c": cur}).scalar()


def _hist_tx(s, acc: int, day: date, amount: str, cur: str, anchor: bool = False) -> None:
    """A ledger row; anchor=True gives apply_add_balance_adjustment's row shape."""
    s.execute(text(
        "INSERT INTO transactions (date, amount, currency, merchant, category, account_id, is_transfer) "
        "VALUES (:d, :a, :c, 'zz43 hist', :cat, :acc, :anchor)"),
        {"d": datetime(day.year, day.month, day.day, 12), "a": amount, "c": cur,
         "cat": "Adjustment" if anchor else None, "acc": acc, "anchor": anchor})


def _hist_rate(s, day: date, rate: str) -> None:
    s.execute(text(
        "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source, fetched_at) "
        "VALUES (:d, 'USD', 'IDR', :r, 'frankfurter', now())"), {"d": day, "r": rate})


@pytest.fixture()
def history_env(monkeypatch):
    """An IDR and a USD account, each with an Adjustment; one range prefill point (1995-06-30)."""
    _stub_fx(monkeypatch, live=None, ranges={date(1995, 6, 30): Decimal("16000.000000")})
    _clean()
    s = SessionLocal()
    try:
        idr = _hist_account(s, "ZZ43 hist idr", "IDR")
        usd = _hist_account(s, "ZZ43 hist usd", "USD")
        _hist_tx(s, idr, date(1995, 4, 10), "1000000.00", "IDR")
        _hist_tx(s, idr, date(1995, 12, 29), "1000.00", "IDR", anchor=True)
        _hist_tx(s, usd, date(1995, 4, 10), "100.00", "USD")
        _hist_tx(s, usd, date(1995, 4, 15), "10.00", "USD", anchor=True)
        _hist_rate(s, date(1995, 4, 28), "15900.000000")
        _hist_rate(s, date(1995, 5, 31), "15950.000000")
        s.commit()
    finally:
        s.close()
    try:
        yield
    finally:
        _clean()


def _hist_row(month: str) -> dict:
    rows = reconstruction.monthly_liquid_series(months=_hist_months())["rows"]
    return next(r for r in rows if r["month"] == month)


def test_history_to_idr_by_account_pure():
    conv = getattr(reconstruction, "_to_idr_by_account", None)
    assert callable(conv)
    cur = {"U": "USD"}
    assert conv({"I": Decimal("5.00")}, cur, None) == {"I": Decimal("5.00")}
    assert conv({"U": Decimal("110.00")}, cur, Decimal("15900")) == {"U": Decimal("1749000.00")}
    assert conv({"U": Decimal("110.00")}, cur, None) is None
    assert conv({"U": Decimal("0.00")}, cur, None) == {"U": Decimal("0.00")}
    assert conv({"U": Decimal("0.33")}, cur, Decimal("16000.5")) == {"U": Decimal("5280.17")}


def test_history_converts_at_month_end_rate(history_env):
    for month, usd in (("1995-04", "1749000.00"), ("1995-05", "1754500.00"), ("1995-06", "1760000.00")):
        row = _hist_row(month)
        assert row["honest"] is True, row
        assert row["liquid_by_account"]["ZZ43 hist usd"] == Decimal(usd)  # Sunday month-end uses Friday's rate
        assert row["liquid_by_account"]["ZZ43 hist idr"] == Decimal("1000000.00")
        assert row["liquid_total"] == sum(row["liquid_by_account"].values(), Decimal("0.00"))


def test_history_fx_unavailable_gap(history_env):
    row = _hist_row("1995-07")
    assert (row["honest"], row["gap_reason"], row["liquid_by_account"]) == (False, "fx_unavailable", None)
    assert "fx_unavailable" in reconstruction.GAP_REASONS


def test_history_parity_newest_usd_matches_account_balances(history_env, monkeypatch):
    _stub_fx(monkeypatch, live=Decimal("16200"), ranges={})
    newest = reconstruction.reconstructed_liquid_by_month(months=1)[-1]["by_account"]
    with engine.connect() as conn:
        rate = fx.spot_stale_ok("USD", conn)[0]
        usd_id = conn.execute(text("SELECT id FROM accounts WHERE name = 'ZZ43 hist usd'")).scalar()
    native = {"ZZ43 hist usd": newest[usd_id]}  # raw by_account is keyed by account id (48-07)
    idr = reconstruction._to_idr_by_account(native, {"ZZ43 hist usd": "USD"}, rate)["ZZ43 hist usd"]
    bal = _row(tools.TOOLS["account_balances"]()["rows"], "ZZ43 hist usd")
    assert idr == Decimal("1782000.00")
    assert float(idr) == bal["current_balance"]


def test_history_unanchored_usd_converts_at_month_end_rate(history_env):
    """A USD account with rows but no Adjustment is converted like any other;
    with no rows yet it contributes exactly 0."""
    s = SessionLocal()
    try:
        acc = _hist_account(s, "ZZ43 hist usd2", "USD")
        _hist_tx(s, acc, date(1995, 8, 10), "50.00", "USD")
        _hist_rate(s, date(1995, 8, 31), "16050.000000")
        s.commit()
    finally:
        s.close()
    aug = _hist_row("1995-08")
    assert aug["honest"] is True, aug
    assert aug["liquid_by_account"]["ZZ43 hist usd2"] == Decimal("50.00") * Decimal("16050.000000")
    may = _hist_row("1995-05")
    assert may["honest"] is True
    assert may["liquid_by_account"]["ZZ43 hist usd2"] == Decimal("0.00")


def test_history_drift_estimate_skips_usd(history_env):
    before = reconstruction.liquid_drift_estimate()
    s = SessionLocal()
    try:
        acc = _hist_account(s, "ZZ43 hist usd3", "USD")
        _hist_tx(s, acc, date(1995, 4, 20), "-50.00", "USD", anchor=True)
        s.commit()
    finally:
        s.close()
    assert reconstruction.liquid_drift_estimate() == before


# --- plain per-account sum (quick 261107-mfr) -------------------------------

@pytest.fixture()
def plain_env(monkeypatch):
    """No seeds, no rates, no network: the trend tests add their own ZZ43 accounts."""
    _stub_fx(monkeypatch, live=None, ranges={})
    _clean()
    try:
        yield
    finally:
        _clean()


def _hist_correction(s, label: str, day: date, amount: str) -> None:
    s.execute(text(
        "INSERT INTO net_worth_corrections (source, orig_account, date, amount, owner_user_id) "
        "VALUES ('corrections_260620', :l, :d, :a, (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1))"),
        {"l": label, "d": day, "a": amount})


def _trend_by_account(name: str, months: dict[str, str]) -> None:
    """Assert one named account's liquid value, month by month, from the series."""
    rows = {r["month"]: r for r in reconstruction.monthly_liquid_series(months=_hist_months())["rows"]}
    for month, want in months.items():
        row = rows[month]
        assert row["honest"] is True, (month, row)
        assert row["liquid_by_account"][name] == Decimal(want), (month, row["liquid_by_account"][name])


def test_trend_unadjusted_account_plots_every_month_through_endpoint(plain_env, authed):
    s = SessionLocal()
    try:
        acc = _hist_account(s, "ZZ43 trend a", "IDR")
        _hist_tx(s, acc, date(1995, 4, 10), "100.00", "IDR")
        _hist_tx(s, acc, date(1995, 6, 10), "50.00", "IDR")
        s.commit()
    finally:
        s.close()
    body = authed.get("/cashflow/networth-history", params={"months": _hist_months()}).json()
    by_month = {r["month"]: r["liquid"] for r in body["rows"]}
    assert by_month["1995-03"]["gap_reason"] == "pre_ledger"
    assert by_month["1995-03"]["honest"] is False
    later = [m for m in sorted(by_month) if m >= "1995-04"]
    assert later[-1] == body["rows"][-1]["month"]
    for month in later:
        liquid = by_month[month]
        assert liquid["honest"] is True and liquid["gap_reason"] is None, (month, liquid)
        assert liquid["valuation_basis"] == "ledger_plus_corrections"
        want = 100.0 if month < "1995-06" else 150.0
        assert liquid["by_account"]["ZZ43 trend a"] == pytest.approx(want), month


def test_trend_month_without_records_equals_previous_month_per_account(plain_env):
    s = SessionLocal()
    try:
        a = _hist_account(s, "ZZ43 trend a", "IDR")
        b = _hist_account(s, "ZZ43 trend b", "IDR")
        _hist_tx(s, a, date(1995, 4, 10), "100.00", "IDR")
        _hist_tx(s, b, date(1995, 5, 10), "30.00", "IDR")
        _hist_tx(s, a, date(1995, 6, 10), "20.00", "IDR")
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-04": "100.00", "1995-05": "100.00", "1995-06": "120.00", "1995-07": "120.00"})
    _trend_by_account("ZZ43 trend b", {"1995-04": "0.00", "1995-05": "30.00", "1995-06": "30.00", "1995-07": "30.00"})


def test_trend_adjustment_moves_its_month_and_later_only(plain_env):
    s = SessionLocal()
    try:
        a = _hist_account(s, "ZZ43 trend a", "IDR")
        _hist_tx(s, a, date(1995, 4, 10), "100.00", "IDR")
        _hist_tx(s, a, date(1995, 6, 15), "40.00", "IDR", anchor=True)
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-04": "100.00", "1995-05": "100.00", "1995-06": "140.00", "1995-07": "140.00"})


def test_trend_edit_then_delete_moves_that_month_and_later(plain_env):
    s = SessionLocal()
    try:
        a = _hist_account(s, "ZZ43 trend a", "IDR")
        _hist_tx(s, a, date(1995, 4, 10), "100.00", "IDR")
        _hist_tx(s, a, date(1995, 6, 10), "50.00", "IDR")
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-05": "100.00", "1995-06": "150.00", "1995-07": "150.00"})
    s = SessionLocal()
    try:
        s.execute(text("UPDATE transactions SET amount = 80 WHERE date::date = '1995-06-10' "
                       "AND account_id = (SELECT id FROM accounts WHERE name = 'ZZ43 trend a')"))
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-05": "100.00", "1995-06": "180.00", "1995-07": "180.00"})
    s = SessionLocal()
    try:
        s.execute(text("DELETE FROM transactions WHERE date::date = '1995-06-10' "
                       "AND account_id = (SELECT id FROM accounts WHERE name = 'ZZ43 trend a')"))
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-05": "100.00", "1995-06": "100.00", "1995-07": "100.00"})


def test_trend_corrections_stop_at_the_first_adjustment(plain_env):
    s = SessionLocal()
    try:
        a = _hist_account(s, "ZZ43 trend a", "IDR")
        _hist_tx(s, a, date(1995, 4, 10), "100.00", "IDR")
        _hist_correction(s, "ZZ43 trend a", date(1995, 4, 12), "50.00")
        _hist_tx(s, a, date(1995, 6, 15), "30.00", "IDR", anchor=True)
        s.commit()
    finally:
        s.close()
    _trend_by_account("ZZ43 trend a", {"1995-04": "150.00", "1995-05": "150.00", "1995-06": "130.00", "1995-07": "130.00"})


def test_trend_correction_label_without_live_account_never_enters_liquid(plain_env):
    s = SessionLocal()
    try:
        a = _hist_account(s, "ZZ43 trend a", "IDR")
        _hist_tx(s, a, date(1995, 4, 10), "100.00", "IDR")
        _hist_correction(s, "ZZ43 trend ghost", date(1995, 4, 12), "77.00")
        s.commit()
    finally:
        s.close()

    def ghost_never_listed():
        rows = reconstruction.monthly_liquid_series(months=_hist_months())["rows"]
        honest = [r for r in rows if r["honest"]]
        assert honest
        assert all("ZZ43 trend ghost" not in r["liquid_by_account"] for r in honest)

    ghost_never_listed()
    s = SessionLocal()
    try:
        _hist_tx(s, s.execute(text("SELECT id FROM accounts WHERE name = 'ZZ43 trend a'")).scalar(),
                 date(1995, 6, 15), "1.00", "IDR", anchor=True)
        s.commit()
    finally:
        s.close()
    ghost_never_listed()


def test_trend_gap_reasons_are_pre_ledger_and_fx_only():
    assert reconstruction.GAP_REASONS == ("pre_ledger", "fx_unavailable")


# --- composition: investment carry-forward, FX path (quick 261107-mfr) -------

from backend import net_worth_history  # noqa: E402


def _liq_row(month: str, total: str | None = "10.00") -> dict:
    ok = total is not None
    return {"month": month, "liquid_by_account": {"x": Decimal(total)} if ok else None,
            "liquid_total": Decimal(total) if ok else None,
            "valuation_basis": "ledger_plus_corrections" if ok else None,
            "honest": ok, "gap_reason": None if ok else "fx_unavailable"}


def _inv_row(month: str, total: str | None = None, as_of: str | None = None, basis: str = "snapshot") -> dict:
    ok = total is not None
    return {"month": month, "investment_by_position": {"T": Decimal(total)} if ok else None,
            "investment_total": Decimal(total) if ok else None,
            "valuation_basis": basis if ok else None, "as_of_date": as_of if ok else None,
            "honest": ok, "gap_reason": None if ok else "no_snapshot"}


def _stub_halves(monkeypatch, liquid_rows=None, investment_rows=None) -> list[int]:
    """Replace either half with fixed rows (the last `months` of them). Returns the
    list the investment stub appends each requested `months` to."""
    asked: list[int] = []
    if liquid_rows is not None:
        monkeypatch.setattr(
            net_worth_history, "monthly_liquid_series",
            lambda months, *, conn: {"rows": liquid_rows[-months:]})
    if investment_rows is not None:
        def _inv(months, *, db):
            asked.append(months)
            return {"rows": investment_rows[-months:]}
        monkeypatch.setattr(net_worth_history, "monthly_investment_series", _inv)
    return asked


_M5 = ["1995-01", "1995-02", "1995-03", "1995-04", "1995-05"]


def _carry_inputs():
    liquid = [_liq_row(m) for m in _M5]
    investment = [
        _inv_row("1995-01"),
        _inv_row("1995-02", "100.00", "1995-02-27"),
        _inv_row("1995-03"),
        _inv_row("1995-04"),
        _inv_row("1995-05", "200.00", "1995-05-30"),
    ]
    return liquid, investment


def test_trend_investment_gap_carries_the_previous_known_month(monkeypatch):
    liquid, investment = _carry_inputs()
    _stub_halves(monkeypatch, liquid, investment)
    rows = {r["month"]: r for r in net_worth_history.monthly_net_worth_series(months=5)["rows"]}
    for month in ("1995-03", "1995-04"):  # two consecutive gaps both carry from 1995-02
        inv = rows[month]["investment"]
        assert (inv["total"], inv["as_of_date"], inv["valuation_basis"]) == (Decimal("100.00"), "1995-02-27", "snapshot")
        assert inv["by_position"] == {"T": Decimal("100.00")}
        assert (inv["honest"], inv["gap_reason"]) == (True, None)
        assert (rows[month]["honest"], rows[month]["total"], rows[month]["gap_reason"]) == (True, Decimal("110.00"), None)
    assert rows["1995-05"]["total"] == Decimal("210.00")


def test_trend_months_before_the_first_investment_value_stay_gapped(monkeypatch):
    liquid, investment = _carry_inputs()
    _stub_halves(monkeypatch, liquid, investment)
    first = {r["month"]: r for r in net_worth_history.monthly_net_worth_series(months=5)["rows"]}["1995-01"]
    assert (first["honest"], first["total"], first["gap_reason"]) == (False, None, "investment_half_gapped")
    assert first["investment"]["gap_reason"] == "no_snapshot"
    assert first["liquid"]["total"] == Decimal("10.00") and first["liquid"]["honest"] is True


def test_trend_carry_does_not_depend_on_the_window(monkeypatch):
    liquid, investment = _carry_inputs()
    asked = _stub_halves(monkeypatch, liquid, investment)
    short = net_worth_history.monthly_net_worth_series(months=2)["rows"]
    assert asked == [2, 600]  # the window opens on a gap, so one wider re-read seeds the carry
    full = {r["month"]: r for r in net_worth_history.monthly_net_worth_series(months=5)["rows"]}
    assert [r["month"] for r in short] == ["1995-04", "1995-05"]
    assert short[0] == full["1995-04"]
    assert short[0]["investment"]["total"] == Decimal("100.00")


def test_trend_usable_window_makes_one_investment_read(monkeypatch):
    liquid, investment = _carry_inputs()
    asked = _stub_halves(monkeypatch, liquid, investment)
    net_worth_history.monthly_net_worth_series(months=1)
    assert asked == [1]


def test_trend_total_survives_a_broken_live_balance_read(monkeypatch):
    liquid, investment = _carry_inputs()
    _stub_halves(monkeypatch, liquid, investment)

    def boom():
        raise RuntimeError("no live read may gate the series")

    monkeypatch.setattr(tools, "account_balances", boom)
    newest = net_worth_history.monthly_net_worth_series(months=5)["rows"][-1]
    assert (newest["honest"], newest["total"], newest["gap_reason"]) == (True, Decimal("210.00"), None)
    assert len(net_worth_history.COMPOSED_GAP_REASONS) == 3


def _recording_range(monkeypatch) -> list[tuple]:
    calls: list[tuple] = []
    inner = fx.FX_RANGE_ADAPTERS["frankfurter"]

    def _rec(base, quote, start, end):
        calls.append((start, end))
        return inner(base, quote, start, end)

    monkeypatch.setitem(fx.FX_RANGE_ADAPTERS, "frankfurter", _rec)
    return calls


def test_trend_usd_without_adjustment_uses_month_end_rate_from_one_range_fetch(monkeypatch):
    _stub_fx(monkeypatch, live=None, ranges={date(1995, 4, 28): Decimal("15900"), date(1995, 5, 31): Decimal("15950")})
    calls = _recording_range(monkeypatch)
    _clean()
    try:
        s = SessionLocal()
        try:
            acc = _hist_account(s, "ZZ43 trend usd", "USD")
            _hist_tx(s, acc, date(1995, 4, 10), "100.00", "USD")
            _hist_tx(s, acc, date(1995, 5, 10), "10.00", "USD")
            _hist_tx(s, acc, date(1995, 6, 10), "-110.00", "USD")
            s.commit()
        finally:
            s.close()
        for _ in range(2):  # the second read is served from the rate cache
            _trend_by_account("ZZ43 trend usd", {"1995-04": "1590000.00", "1995-05": "1754500.00", "1995-06": "0.00"})
        assert calls == [(date(1995, 4, 23), date(1995, 5, 31))]
    finally:
        _clean()


def test_trend_newest_usd_month_converts_at_spot(monkeypatch):
    _stub_fx(monkeypatch, live=Decimal("16200"), ranges={})
    _clean()
    try:
        s = SessionLocal()
        try:
            acc = _hist_account(s, "ZZ43 trend usd", "USD")
            _hist_tx(s, acc, date.today().replace(day=1), "100.00", "USD")
            s.commit()
        finally:
            s.close()
        newest = reconstruction.monthly_liquid_series(months=_hist_months())["rows"][-1]
        assert newest["honest"] is True, newest
        assert newest["liquid_by_account"]["ZZ43 trend usd"] == Decimal("1620000.00")
    finally:
        _clean()


def test_trend_no_rate_gaps_the_liquid_half_and_never_carries(plain_env, monkeypatch):
    s = SessionLocal()
    try:
        idr = _hist_account(s, "ZZ43 trend a", "IDR")
        usd = _hist_account(s, "ZZ43 trend usd", "USD")
        _hist_tx(s, idr, date(1995, 4, 10), "10.00", "IDR")
        _hist_tx(s, usd, date(1995, 6, 10), "100.00", "USD")
        s.commit()
    finally:
        s.close()
    rows = {r["month"]: r for r in reconstruction.monthly_liquid_series(months=_hist_months())["rows"]}
    assert rows["1995-05"]["honest"] is True  # only IDR is held, no rate needed
    assert rows["1995-05"]["liquid_by_account"]["ZZ43 trend a"] == Decimal("10.00")
    for month in ("1995-06", "1995-07", "1995-12"):
        r = rows[month]
        assert (r["honest"], r["gap_reason"], r["liquid_by_account"]) == (False, "fx_unavailable", None), month

    # composed with a usable investment half: only the liquid half is gapped
    months = sorted(rows)
    _stub_halves(monkeypatch, None, [_inv_row(m, "5.00", "1995-01-31") for m in months])
    composed = {r["month"]: r for r in net_worth_history.monthly_net_worth_series(months=len(months))["rows"]}
    jun = composed["1995-06"]
    assert (jun["honest"], jun["total"], jun["gap_reason"]) == (False, None, "liquid_half_gapped")
    assert jun["liquid"]["total"] is None and jun["investment"]["total"] == Decimal("5.00")
