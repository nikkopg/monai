"""
Nyquist Wave 0 scaffold for Phase 12 (ACCT-03) — typed accounts.

Encodes Criterion 1 (D-02 classification, zero NULL), the CHECK+default
constraint (`accounts.type` becomes a real discriminator), and Criterion 3
(transfer/funding pairing columns on transactions and portfolio_events).

The tests below run against `backend.db.engine`, which after 24-01 is
`monai_test`, not the live DB. `test_account_classification` (D-02
classification of every LIVE account) is explicitly about the live data
itself and is NOT here — it moved to
backend/tests_live_audit/test_live_invariants.py (D-05 Rule B,
24-CONTEXT.md). The three tests that remain read/introspect migration 010's
schema and constraints, which exist on any migrated database:
  - test_account_type_map lazy-loads the migration module INSIDE the test
    body via importlib.
  - test_type_check_and_default proves the CHECK constraint and server
    default, rolling back both probes.
  - test_pairing_columns introspects column/index metadata.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.db import engine

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "010_typed_accounts.py"
)


def _load_migration_010():
    """Load 010_typed_accounts.py as a standalone module via importlib.

    Called INSIDE the test body (not at module scope) so collection succeeds
    before the migration file exists — the RED-phase failure (missing file)
    surfaces as a test failure, not a collection error.
    """
    spec = importlib.util.spec_from_file_location("migration_010", MIGRATION_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load migration spec from {MIGRATION_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Criterion 1 — D-02 classification
# ---------------------------------------------------------------------------


def test_account_type_map():
    """The migration's audited backfill map matches D-02 exactly."""
    migration = _load_migration_010()
    assert migration.ACCOUNT_TYPE == {1: "liquid", 2: "liquid", 3: "investment", 559: "liquid"}


# test_account_classification (D-02 live classification, specific live
# account ids, exactly one live "Investments" account) moved to
# backend/tests_live_audit/test_live_invariants.py (D-05 Rule B,
# 24-CONTEXT.md) — its assertions are explicitly about the live data itself.


# ---------------------------------------------------------------------------
# CHECK + server default
# ---------------------------------------------------------------------------


def test_type_check_and_default():
    """`type` is a real DB-enforced discriminator: CHECK rejects unknown
    values, and omitting it defaults to 'liquid'. Both probes roll back so
    the live DB is unchanged."""
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        "INSERT INTO accounts (name, type, currency, owner_user_id) "
                        "VALUES (:n, 'bogus', 'IDR', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1))"
                    ),
                    {"n": "zz-typed-accounts-check-test"},
                )
        finally:
            trans.rollback()

    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(
                text("INSERT INTO accounts (name, currency, owner_user_id) VALUES (:n, 'IDR', (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1))"),
                {"n": "zz-typed-accounts-default-test"},
            )
            result = conn.execute(
                text("SELECT type FROM accounts WHERE name = :n"),
                {"n": "zz-typed-accounts-default-test"},
            ).scalar()
            assert result == "liquid"
        finally:
            trans.rollback()


# ---------------------------------------------------------------------------
# Criterion 3 — transfer/funding pairing columns
# ---------------------------------------------------------------------------


def test_pairing_columns():
    """transactions.transfer_pair_id and portfolio_events.source_account_id
    exist, are nullable, and are indexed."""
    insp = sa.inspect(engine)

    tx_cols = {c["name"]: c for c in insp.get_columns("transactions")}
    assert "transfer_pair_id" in tx_cols
    assert tx_cols["transfer_pair_id"]["nullable"] is True
    tx_indexed_cols = {
        col for idx in insp.get_indexes("transactions") for col in idx["column_names"]
    }
    assert "transfer_pair_id" in tx_indexed_cols

    pe_cols = {c["name"]: c for c in insp.get_columns("portfolio_events")}
    assert "source_account_id" in pe_cols
    assert pe_cols["source_account_id"]["nullable"] is True
    pe_indexed_cols = {
        col for idx in insp.get_indexes("portfolio_events") for col in idx["column_names"]
    }
    assert "source_account_id" in pe_indexed_cols
