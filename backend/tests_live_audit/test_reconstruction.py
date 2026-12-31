"""
Tests for alembic/versions/014_recon_backfill.py — Phase 20 Liquid-Side
Reconstruction (RECON-01, RECON-02, D-02, D-05.2, D-12, D-13).

This is the single test file for the whole phase; later plans (20-02, 20-03)
append to it.

LIVE AUDIT — this file lives in backend/tests_live_audit/, outside
`testpaths` (pyproject.toml) and outside backend/tests/conftest.py's guard,
so a default `pytest` run never collects it and it never inherits the
guarded conftest's monai_test default or its refusal. It is re-run
deliberately against live `monai`:
`DATABASE_URL=postgresql+psycopg://monai:$POSTGRES_PASSWORD@localhost:5434/monai .venv/bin/pytest backend/tests_live_audit/test_reconstruction.py -x -q -p no:cacheprovider`

The rule,
stated in words so it is unambiguous and so the phase-wide acceptance grep for
a session-persist call over this file stays clean: no test in this file may
persist its session on any receiver — not the Session, not a Connection. Every
mutation is undone before the test returns, and the blast-radius test asserts
the live row count is unchanged afterwards.

The migration module lives under alembic/versions/ (not an importable package)
so it is loaded via importlib, exactly as test_category_migration.py /
test_transfer_retro_pairing.py do.
"""

import csv
import importlib.util
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "014_recon_backfill.py"
)
REPO_ROOT = MIGRATION_PATH.parents[2]
FIXTURE_PATH = REPO_ROOT / "alembic" / "data" / "corrections_260620.csv"
_SOURCE = "corrections_260620"

# The fixture is the user's own recovered transactions: personal data,
# gitignored, present only on the machine that derived it.
requires_fixture = pytest.mark.skipif(
    not FIXTURE_PATH.exists(), reason="local-only corrections fixture absent"
)


def _ensure_real_alembic_package() -> None:
    """Bypass this repo's own alembic/ scaffold (see test_category_migration.py
    for the full rationale) so `from alembic import op` resolves to the real
    pip-installed package rather than the local versions/ directory."""
    cached = sys.modules.get("alembic")
    if cached is not None and hasattr(cached, "op"):
        return
    if cached is not None:
        del sys.modules["alembic"]
    shadow_init = (REPO_ROOT / "alembic" / "__init__.py").resolve()
    original_path = list(sys.path)
    try:
        sys.path = [
            p for p in sys.path
            if (Path(p or ".") / "alembic" / "__init__.py").resolve() != shadow_init
        ]
        import alembic  # noqa: F401
    finally:
        sys.path = original_path
    if not hasattr(sys.modules.get("alembic"), "op"):
        raise ImportError(
            "could not resolve the installed alembic package (only found this "
            f"repo's own scaffold at {shadow_init})"
        )


@pytest.fixture(scope="module")
def migration():
    """Load 014_recon_backfill.py standalone via importlib.

    Fails with FileNotFoundError/ImportError until the migration file exists —
    that is the intended RED-phase failure (module missing, not a bug here).
    """
    _ensure_real_alembic_package()
    spec = importlib.util.spec_from_file_location("migration_014", MIGRATION_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load migration spec from {MIGRATION_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# DB fixtures — skip if Postgres not available (matches test_write_tools.py)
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


# ---------------------------------------------------------------------------
# Independent transfer-pair matcher (false-pass guard, D-05.2)
#
# Deliberately NOT migration.transfer_pair_closure — the test recomputes pair
# sums from the fixture's raw amount strings via its own csv.DictReader so a
# shared sign-normalisation bug cannot cancel itself out on both sides.
# ---------------------------------------------------------------------------

def _independent_transfer_legs():
    with open(FIXTURE_PATH, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["is_transfer"] == "true"]


def _independent_pairing(legs):
    """Greedy match each leg to a counter-leg on (date, -amount) with a
    different orig_account, consuming each counter-leg once. Returns
    (pairs, unmatched)."""
    remaining = list(legs)
    pairs = []
    unmatched = []
    while remaining:
        leg = remaining.pop(0)
        want = -Decimal(leg["amount"])
        match_idx = None
        for i, cand in enumerate(remaining):
            if (
                cand["date"] == leg["date"]
                and Decimal(cand["amount"]) == want
                and cand["orig_account"] != leg["orig_account"]
            ):
                match_idx = i
                break
        if match_idx is None:
            unmatched.append(leg)
        else:
            pairs.append((leg, remaining.pop(match_idx)))
    return pairs, unmatched


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@requires_fixture
def test_migration_row_count_is_exactly_177(migration, db_session):
    """RECON-01, D-02 — the fixture and the live table both hold exactly 177
    rows with identical per-account counts and sums, and assert_expected_shape
    aborts on any other shape. Expected values are read from the local
    fixture at runtime, never hardcoded (they are personal data)."""
    rows = migration.load_corrections(migration._CSV_PATH)
    assert len(rows) == 177, len(rows)
    expected_sums: dict[str, Decimal] = {}
    for r in rows:
        expected_sums[r["orig_account"]] = expected_sums.get(r["orig_account"], Decimal("0.00")) + r["amount"]

    # The abort is real, not decorative: a truncated row set must raise.
    with pytest.raises(RuntimeError):
        migration.assert_expected_shape(rows[:-1])

    # Live table — read-only, insert nothing.
    live_total = db_session.execute(
        text("SELECT count(*) FROM net_worth_corrections WHERE source = :s"),
        {"s": _SOURCE},
    ).scalar()
    assert live_total == 177, live_total

    live_sums = dict(
        db_session.execute(
            text(
                "SELECT orig_account, sum(amount) FROM net_worth_corrections "
                "WHERE source = :s GROUP BY orig_account"
            ),
            {"s": _SOURCE},
        ).all()
    )
    assert live_sums == expected_sums, (live_sums, expected_sums)
    assert "Investements" in live_sums, live_sums


@requires_fixture
def test_transfer_pair_closure_all_55(migration):
    """RECON-02 / D-05.2 — 110 transfer legs resolve into 55 disjoint pairs,
    each summing to exactly zero, verified independently of the module."""
    rows = migration.load_corrections(migration._CSV_PATH)
    assert migration.transfer_pair_closure(rows) == []

    # Independent verification from the raw fixture strings.
    legs = _independent_transfer_legs()
    assert len(legs) == 110, len(legs)
    pairs, unmatched = _independent_pairing(legs)
    assert unmatched == [], unmatched
    assert len(pairs) == 55, len(pairs)
    for a, b in pairs:
        assert Decimal(a["amount"]) + Decimal(b["amount"]) == Decimal("0.00"), (a, b)


@requires_fixture
def test_migration_blast_radius(migration, db_session):
    """RECON-01 — read-only: the migration's rows are all still there, 177 of them.

    The insert path's blast radius (net_worth_corrections +177, audit_log +1, nothing else)
    is proven by the migration's own abort checks and by monai_test runs, never by writing
    to the live database. This test only counts rows."""
    from backend.db import engine

    with engine.connect() as c:
        present = c.execute(
            text("SELECT count(*) FROM net_worth_corrections WHERE source = :s"),
            {"s": _SOURCE},
        ).scalar()
    assert present == 177, present


def test_no_live_importer_or_write_calls(migration):
    """D-12, T-20-02 — static prohibitions: 014 imports nothing from the app
    package, constructs no ORM row, and issues no write against the live ledger
    or account tables."""
    import re

    source_lines = Path(migration.__file__).read_text(encoding="utf-8").splitlines()

    def _offending(pattern, flags=0):
        rx = re.compile(pattern, flags)
        return [(i + 1, ln) for i, ln in enumerate(source_lines) if rx.search(ln)]

    app_imports = _offending(r"^[ \t]*(from|import)[ \t]+backend")
    assert not app_imports, f"application import(s): {app_imports}"

    orm_ctor = _offending(r"\bTransaction[ \t]*\(")
    assert not orm_ctor, f"ORM row constructor(s): {orm_ctor}"

    live_writes = _offending(
        r"(INSERT[ \t]+INTO|UPDATE|DELETE[ \t]+FROM)[ \t]+(transactions|accounts)\b",
        re.IGNORECASE,
    )
    assert not live_writes, f"live-ledger write(s): {live_writes}"


@requires_fixture
def test_audit_payload_is_json_serializable(migration):
    """D-13, T-20-05 — the audit payload json.dumps cleanly and every money
    value in it is a str, never a raw Decimal."""
    rows = migration.load_corrections(migration._CSV_PATH)
    payload = migration.build_audit_payload(rows)

    json.dumps(payload)  # raises TypeError if a Decimal slipped in

    for account, info in payload["by_account"].items():
        assert isinstance(info["sum"], str), (account, type(info["sum"]))
        assert not isinstance(info["sum"], Decimal), account


# ---------------------------------------------------------------------------
# backend/reconstruction.py — plan 20-02 (RECON-02, RECON-03)
# ---------------------------------------------------------------------------

def test_additive_restoration_invariant(db_session):
    """RECON-02 / D-05.1, asserted in its D-03-gated form. For every bucket
    and every live liquid account:
    reconstructed[name] == live_ledger_sum(name, end_excl) + recovered(name, end_excl)
    where recovered is Decimal("0.00") on/after that account's first
    Adjustment date and otherwise the sum of that label's correction rows
    dated before end_excl. D-05.1 read literally ("for every bucket") and
    D-05.3 (anchor parity) are mutually exclusive at the 2026-09 bucket;
    D-05.3 wins, so the recovered component is gated to zero from each
    account's anchor onward — this test asserts exactly that gated form, not
    the ungated formula (see backend/reconstruction.py's module docstring
    for the full reconciliation).

    False-pass guard: the expected live-ledger sum is computed here with its
    own raw text() statement matching apply_add_balance_adjustment's
    unfiltered form, never via any helper or constant imported from
    backend.reconstruction — a shared filtered-SUM bug would otherwise pass
    on both sides.

    Also includes the repartition guard: for every label in a bucket's
    by_account map (including "Investements", which has no live account),
    the delta from that label's own live ledger sum is EITHER exactly
    Decimal("0.00") OR exactly that same label's own correction sum, never a
    third value and never a different label's sum — proving restoration
    only adds, never repartitions. Guarded against vacuity: the non-zero
    branch must be taken at least once across the 48 buckets.
    """
    from backend.reconstruction import _SOURCE, reconstructed_liquid_by_month

    accounts = dict(
        db_session.execute(
            text("SELECT name, id FROM accounts WHERE type = 'liquid'")
        ).all()
    )
    anchor_dates = dict(
        db_session.execute(
            text(
                "SELECT a.name, MIN(t.date)::date FROM transactions t "
                "JOIN accounts a ON a.id = t.account_id "
                "WHERE a.type = 'liquid' AND t.category = 'Adjustment' "
                "GROUP BY a.name"
            )
        ).all()
    )

    def _live_ledger_sum(account_id, end_excl):
        return Decimal(
            str(
                db_session.execute(
                    text(
                        "SELECT COALESCE(SUM(amount), 0) FROM transactions "
                        "WHERE account_id = :id AND date < :end_excl"
                    ),
                    {"id": account_id, "end_excl": end_excl},
                ).scalar()
            )
        )

    def _correction_sum(label, end_excl):
        return Decimal(
            str(
                db_session.execute(
                    text(
                        "SELECT COALESCE(SUM(amount), 0) FROM net_worth_corrections "
                        "WHERE source = :source AND orig_account = :label AND date < :end_excl"
                    ),
                    {"source": _SOURCE, "label": label, "end_excl": end_excl},
                ).scalar()
            )
        )

    buckets = reconstructed_liquid_by_month(months=48)
    assert len(buckets) == 48, len(buckets)

    non_zero_branch_taken = False
    for bucket in buckets:
        end_excl = bucket["end_excl"]
        month_end = end_excl - timedelta(days=1)
        reconstructed = bucket["by_account"]

        for name, account_id in accounts.items():
            live_sum = _live_ledger_sum(account_id, end_excl)
            account_anchor = anchor_dates.get(name)
            gate_open = account_anchor is None or month_end < account_anchor
            recovered = _correction_sum(name, end_excl) if gate_open else Decimal("0.00")
            expected = live_sum + recovered
            assert reconstructed[account_id] == expected, (
                bucket["month"], name, reconstructed[account_id], expected
            )

        # 48-07: by_account is keyed by account id and correction labels with no live
        # account sit in by_label; fold both back to one label -> value map for this guard.
        labelled = {name: reconstructed[account_id] for name, account_id in accounts.items()}
        labelled.update(bucket["by_label"])
        for label, value in labelled.items():
            live_sum = _live_ledger_sum(accounts[label], end_excl) if label in accounts else Decimal("0.00")
            delta = value - live_sum
            own_correction = _correction_sum(label, end_excl)
            assert delta in (Decimal("0.00"), own_correction), (
                f"bucket={bucket['month']} label={label} delta={delta} "
                f"permitted=(0.00, {own_correction})"
            )
            if delta != Decimal("0.00"):
                non_zero_branch_taken = True

    assert non_zero_branch_taken, "repartition guard is vacuous — no bucket took the non-zero branch"


def test_anchor_parity_2026_09_03(db_session):
    """RECON-02 / D-05.3, load-bearing. reconstructed_total_liquid(2026-09-03)
    equals the live post-adjustment liquid total exactly — the one point in
    history where ledger and truth are known to coincide.

    False-pass guard (bucket assertion): the live side comes from the
    already-tested, production net_worth(), never a hand-rolled duplicate
    query, so a bug that drops a liquid account from the reconstruction
    surfaces as a disagreement with known-good production code. The bucket
    compared is the LATEST (current-month) one, `[-1]`, whose end_excl is
    always after every recorded transaction — so this check holds on any
    calendar date.

    False-pass guard (cutoff-exact assertion): this assertion pins D-05.3 at
    the fixed 2026-09-04 cutoff, independent of the bucket check above and of
    the calendar. It holds as long as every liquid account's FIRST anchor is
    on or before 2026-09-03 — true today, and still true after a D-DEF-04
    anchor, since `_anchor_dates` returns each account's FIRST Adjustment
    date and a new anchor can only move that earlier, never later (user
    decision 3). The reconstructed side here is instead driven through the
    engine's own _LIVE_BY_ACCOUNT_SQL and the real D-03 gate (recovered
    component asserted exactly zero at this cutoff), while the expected side
    is independently re-derived the same way
    test_additive_restoration_invariant does — a per-account `account_id =
    :id` SUM, never reading any constant or helper from
    backend.reconstruction. Routing one side through the engine and the
    other through an independent query is what makes a transfer filter, a
    wrong bound, a dropped/misclassified liquid account, or an ungated
    recovered component surface here; hand-rolling both sides from the same
    formula would degenerate into x == x.
    """
    from backend.reconstruction import (
        _LIVE_BY_ACCOUNT_SQL,
        _RECOVERED_BY_LABEL_SQL,
        _SOURCE,
        _anchor_dates,
        _liquid_anchor,
        reconstructed_liquid_by_month,
    )
    from backend.tools import net_worth

    bucket = reconstructed_liquid_by_month(months=12)[-1]
    reconstructed_total = bucket["total"]

    live_total = net_worth()["liquid_total"]

    q_reconstructed = Decimal(str(reconstructed_total)).quantize(Decimal("1.00"))
    q_live = Decimal(str(live_total)).quantize(Decimal("1.00"))
    assert q_reconstructed == q_live, (
        f"anchor parity mismatch: reconstructed={q_reconstructed} live={q_live} "
        f"diff={q_reconstructed - q_live}"
    )

    # Cutoff-exact assertion, pinned to the anchor date itself rather than
    # the bucket's all-time end_excl.
    anchor_excl = date(2026, 9, 4)
    conn = db_session.connection()

    anchors = _anchor_dates(conn)  # keyed by account id (48-07)
    for name, anchor in anchors.items():
        # Floor, not exact equality (user decision 3): revised decision 1
        # lets a D-DEF-04 anchor move an account's FIRST anchor earlier than
        # 2026-09-03, which the gate/cutoff logic below tolerates fine.
        assert anchor is not None and anchor <= date(2026, 9, 3), (name, anchor)
    liquid_anchor = _liquid_anchor(anchors)
    assert liquid_anchor is not None and liquid_anchor <= date(2026, 9, 3), liquid_anchor

    month_end = anchor_excl - timedelta(days=1)
    from backend import scope

    live_by_account = dict(
        conn.execute(text(_LIVE_BY_ACCOUNT_SQL), scope.uid_params({"end_excl": anchor_excl})).all()
    )
    recovered_by_account, recovered_by_label = {}, {}
    for account_id, label, total in conn.execute(
        text(_RECOVERED_BY_LABEL_SQL), scope.uid_params({"source": _SOURCE, "end_excl": anchor_excl})
    ).all():
        if account_id is None:
            recovered_by_label[label] = total
        else:
            recovered_by_account[account_id] = total

    reconstructed_cutoff_total = Decimal("0.00")
    for account_id, live_value in live_by_account.items():
        account_anchor = anchors.get(account_id)
        gate_open = account_anchor is None or month_end < account_anchor
        recovered_value = (
            recovered_by_account.get(account_id, Decimal("0.00")) if gate_open else Decimal("0.00")
        )
        assert recovered_value == Decimal("0.00"), (account_id, recovered_value)
        reconstructed_cutoff_total += Decimal(str(live_value))
    for label, correction_value in recovered_by_label.items():
        gate_open = liquid_anchor is None or month_end < liquid_anchor
        recovered_value = correction_value if gate_open else Decimal("0.00")
        assert recovered_value == Decimal("0.00"), (label, recovered_value)

    accounts = dict(
        db_session.execute(
            text("SELECT name, id FROM accounts WHERE type = 'liquid'")
        ).all()
    )
    expected_cutoff_total = Decimal("0.00")
    for name, account_id in accounts.items():
        expected_cutoff_total += Decimal(
            str(
                db_session.execute(
                    text(
                        "SELECT COALESCE(SUM(amount), 0) FROM transactions "
                        "WHERE account_id = :id AND date < :anchor_excl"
                    ),
                    {"id": account_id, "anchor_excl": anchor_excl},
                ).scalar()
            )
        )

    q_recon_cutoff = reconstructed_cutoff_total.quantize(Decimal("1.00"))
    q_expected_cutoff = expected_cutoff_total.quantize(Decimal("1.00"))
    assert q_recon_cutoff == q_expected_cutoff, (
        f"anchor-cutoff parity mismatch: reconstructed={q_recon_cutoff} "
        f"expected={q_expected_cutoff} diff={q_recon_cutoff - q_expected_cutoff}"
    )


def _month_end(month_str: str) -> date:
    year, month = (int(p) for p in month_str.split("-"))
    return date(year + (month // 12), (month % 12) + 1, 1) - timedelta(days=1)


def test_every_month_from_ledger_start_has_a_liquid_point(db_session):
    """Each month's liquid point is the plain per-account sum of the records,
    with no adjustment required. Over a window reaching one month before the
    ledger start, a month-end before the first liquid transaction gaps
    `pre_ledger`; every other month is honest or gaps `fx_unavailable`.

    For IDR accounts the expected figure is re-derived here from whole-ledger
    SUMs: the account's transactions up to the month-end, plus its recovered
    corrections while the month-end is still before the account's first
    Adjustment (D-03). Every figure comes from the live rows at run time;
    no amount, name or date is pinned.
    """
    from backend.reconstruction import GAP_REASONS, monthly_liquid_series

    earliest_liquid_tx = db_session.execute(
        text(
            "SELECT MIN(t.date)::date FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id WHERE a.type = 'liquid'"
        )
    ).scalar()
    today = date.today()
    months = (today.year - earliest_liquid_tx.year) * 12 + (today.month - earliest_liquid_tx.month) + 2

    idr_accounts = db_session.execute(
        text(
            "SELECT a.id, a.name, MIN(t.date) FILTER (WHERE t.category = 'Adjustment')::date "
            "FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id "
            "WHERE a.type = 'liquid' AND a.currency = 'IDR' GROUP BY a.id, a.name"
        )
    ).all()

    def scalar(sql: str, **params) -> Decimal:
        return Decimal(str(db_session.execute(text(sql), params).scalar()))

    rows = monthly_liquid_series(months=months)["rows"]
    pre_ledger_seen = honest_seen = False
    for row in rows:
        m_end = _month_end(row["month"])
        end_excl = m_end + timedelta(days=1)
        if m_end < earliest_liquid_tx:
            assert (row["honest"], row["gap_reason"]) == (False, "pre_ledger"), row
            pre_ledger_seen = True
            continue
        if not row["honest"]:
            assert row["gap_reason"] == "fx_unavailable", row
            continue
        honest_seen = True
        assert row["gap_reason"] is None and row["valuation_basis"] == "ledger_plus_corrections", row
        for acc_id, name, first_adjustment in idr_accounts:
            expected = scalar(
                "SELECT COALESCE(SUM(amount), 0) FROM transactions "
                "WHERE account_id = :id AND date < :end_excl",
                id=acc_id,
                end_excl=end_excl,
            )
            if first_adjustment is None or m_end < first_adjustment:
                expected += scalar(
                    "SELECT COALESCE(SUM(amount), 0) FROM net_worth_corrections "
                    "WHERE source = :source AND orig_account = :name AND date < :end_excl",
                    source=_SOURCE,
                    name=name,
                    end_excl=end_excl,
                )
            assert row["liquid_by_account"][name] == expected.quantize(Decimal("0.01")), (
                row["month"], name,
            )
    assert set(r["gap_reason"] for r in rows if not r["honest"]) <= set(GAP_REASONS)
    assert pre_ledger_seen and honest_seen, (pre_ledger_seen, honest_seen)


def test_gap_reason_never_fabricated(db_session):
    """RECON-03 / D-09. Every unreconciled month is a real, explicit null —
    never a guess, an interpolation, or a value carried forward from the
    prior month — and every gap_reason is one of the documented GAP_REASONS
    strings."""
    from backend.reconstruction import GAP_REASONS, monthly_liquid_series

    rows = monthly_liquid_series(months=72)["rows"]
    assert list(rows[0]) == [
        "month",
        "liquid_by_account",
        "liquid_total",
        "valuation_basis",
        "honest",
        "gap_reason",
    ], list(rows[0])

    suspicious_keys = {"estimate", "band", "interpolated", "confidence", "error_margin"}
    prev_non_honest_total = None
    for row in rows:
        assert not (set(row) & suspicious_keys), row

        if row["honest"]:
            assert row["gap_reason"] is None, row
            assert row["liquid_total"] is not None, row
            assert row["liquid_by_account"] is not None, row
            assert row["valuation_basis"] == "ledger_plus_corrections", row
            prev_non_honest_total = None
        else:
            assert row["liquid_total"] is None, row
            assert row["liquid_by_account"] is None, row
            assert row["gap_reason"] in GAP_REASONS, row
            assert row["valuation_basis"] is None, row
            # No carry-forward: two consecutive non-honest rows never share
            # an equal non-None total.
            if row["liquid_total"] is not None and prev_non_honest_total is not None:
                assert row["liquid_total"] != prev_non_honest_total, row
            prev_non_honest_total = row["liquid_total"]


def test_liquid_total_excludes_investements_label(db_session):
    """23.1 D-01/D-05, research Pitfall 1 guard. The raw engine's `total`
    double-books the "Investements" correction label into the liquid side
    (it has no live account, so it joins `by_account` via `recovered_by_label`
    alone). `monthly_liquid_series` must never inherit that raw total: its
    `liquid_by_account` map excludes "Investements" entirely, and the figure
    for each IDR account equals the raw engine's figure for it.
    """
    from backend.reconstruction import monthly_liquid_series, reconstructed_liquid_by_month

    earliest_liquid_tx = db_session.execute(
        text(
            "SELECT MIN(t.date)::date FROM transactions t "
            "JOIN accounts a ON a.id = t.account_id WHERE a.type = 'liquid'"
        )
    ).scalar()
    today = date.today()
    months = (today.year - earliest_liquid_tx.year) * 12 + (today.month - earliest_liquid_tx.month) + 2
    idr_ids = {
        r[0]: r[1]
        for r in db_session.execute(
            text("SELECT name, id FROM accounts WHERE type = 'liquid' AND currency = 'IDR'")
        ).all()
    }

    conn = db_session.connection()
    raw_rows = reconstructed_liquid_by_month(months=months, conn=conn)
    series_rows = monthly_liquid_series(months=months, conn=conn)["rows"]
    assert len(raw_rows) == len(series_rows), (len(raw_rows), len(series_rows))

    non_zero_investements_seen = False
    for raw, row in zip(raw_rows, series_rows):
        assert raw["month"] == row["month"], (raw["month"], row["month"])
        if not row["honest"]:
            continue
        assert "Investements" not in row["liquid_by_account"], row["liquid_by_account"]
        assert row["liquid_total"] == sum(row["liquid_by_account"].values()), row
        for name, account_id in idr_ids.items():
            assert row["liquid_by_account"][name] == raw["by_account"][account_id], (row["month"], name)
        if raw["by_label"].get("Investements", Decimal("0.00")) != Decimal("0.00"):
            non_zero_investements_seen = True

    assert non_zero_investements_seen, "guard is vacuous — no honest row had a non-zero raw Investements value"


def test_reconstruction_module_has_no_write_imports():
    """D-16 / T-20-03. Static check reading backend/reconstruction.py as
    text: no line imports from backend.writes; no line matches an INSERT,
    UPDATE-SET or DELETE statement; no line contains an is_transfer
    predicate. Each failure message prints the offending line number and
    line."""
    import re

    from backend import reconstruction

    source_lines = Path(reconstruction.__file__).read_text(encoding="utf-8").splitlines()

    def _offending(pattern, flags=0):
        rx = re.compile(pattern, flags)
        return [(i + 1, ln) for i, ln in enumerate(source_lines) if rx.search(ln)]

    write_imports = _offending(r"^[ \t]*(from|import)[ \t]+backend\.writes\b")
    assert not write_imports, f"write-module import(s): {write_imports}"

    write_stmts = _offending(
        r"(INSERT[ \t]+INTO|UPDATE[ \t]+[a-z_]+[ \t]+SET|DELETE[ \t]+FROM)", re.IGNORECASE
    )
    assert not write_stmts, f"write statement(s): {write_stmts}"

    transfer_predicates = _offending(r"is_transfer")
    assert not transfer_predicates, f"is_transfer predicate(s): {transfer_predicates}"
