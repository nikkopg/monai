"""Tests for migration 020 (currency model: IDR/USD constraints + transactions_idr).

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the same
server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All
values are synthetic.
"""
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from backend.tests.migration_helpers import _cfg, _columns, _counts, _scalar, scratch_url

PRE_020 = "20116eb89bff"
REV_020 = "c4f2a8e61d93"
NAMES = ("ck_accounts_currency", "ck_transactions_currency", "uq_accounts_id_currency", "fk_transactions_account_currency")


def _names(engine) -> dict[str, list[str]]:
    insp = inspect(engine)
    return {
        "ck_accounts_currency": [c["name"] for c in insp.get_check_constraints("accounts")],
        "ck_transactions_currency": [c["name"] for c in insp.get_check_constraints("transactions")],
        "uq_accounts_id_currency": [u["name"] for u in insp.get_unique_constraints("accounts")],
        "fk_transactions_account_currency": [f["name"] for f in insp.get_foreign_keys("transactions")],
    }


def _col(engine, table: str, column: str):
    with engine.connect() as c:
        return c.execute(
            text(
                "SELECT is_nullable, column_default FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name=:t AND column_name=:c"
            ),
            {"t": table, "c": column},
        ).one_or_none()


def _views(engine) -> set[str]:
    return set(inspect(engine).get_view_names())


def _seed_tx(c, account_id, currency, amount="-12.50"):
    return c.execute(
        text(
            "INSERT INTO transactions (date, amount, currency, account_id, is_transfer) "
            "VALUES ('1901-01-05 12:00', :a, :c, :acc, false) RETURNING id"
        ),
        {"a": amount, "c": currency, "acc": account_id},
    ).scalar()


def test_020_upgrade_is_idempotent_and_reversible(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_020)
    engine = create_engine(scratch_url)
    try:
        assert _scalar(engine, "SELECT current_database()") == make_url(scratch_url).database
        with engine.begin() as c:
            null_acc = c.execute(
                text("INSERT INTO accounts (name, type, currency) VALUES ('ZZ42 mig null', 'liquid', NULL) RETURNING id")
            ).scalar()
            idr_acc = c.execute(
                text("INSERT INTO accounts (name, type, currency) VALUES ('ZZ42 mig idr', 'liquid', 'IDR') RETURNING id")
            ).scalar()
            _seed_tx(c, null_acc, "  ", "-100.00")  # blank currency
            _seed_tx(c, idr_acc, "IDR", "-200.00")
            _seed_tx(c, None, "IDR", "-300.00")
            c.execute(
                text(
                    "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source) "
                    "VALUES ('1901-01-04', 'USD', 'IDR', 16000.000000, 'test')"
                )
            )
        before = _counts(engine)

        command.upgrade(cfg, REV_020)
        assert _scalar(engine, "SELECT version_num FROM alembic_version") == REV_020
        assert _scalar(engine, "SELECT count(*) FROM accounts WHERE currency IS NULL OR currency NOT IN ('IDR','USD')") == 0
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE currency NOT IN ('IDR','USD')") == 0
        nullable, default = _col(engine, "accounts", "currency")
        assert nullable == "NO" and "IDR" in default
        assert "IDR" in _col(engine, "transactions", "currency")[1]
        names = _names(engine)
        for n in NAMES:
            assert names[n].count(n) == 1, n
        fks = {f["name"]: f for f in inspect(engine).get_foreign_keys("transactions")}
        comp = fks["fk_transactions_account_currency"]
        assert comp["constrained_columns"] == ["account_id", "currency"]
        assert comp["referred_columns"] == ["id", "currency"]
        assert any(f["constrained_columns"] == ["account_id"] for f in fks.values())  # original FK kept
        nullable, _ = _col(engine, "fx_rate_cache", "rate_effective_date")
        assert nullable == "YES"
        assert _scalar(engine, "SELECT rate_effective_date FROM fx_rate_cache") is None
        assert {"transactions_idr", "cashflow_transactions"} <= _views(engine)
        assert _counts(engine) == before

        # re-run is a no-op (entrypoint.sh runs upgrade on every boot)
        command.stamp(cfg, PRE_020)
        command.upgrade(cfg, REV_020)
        assert _counts(engine) == before
        again = _names(engine)
        for n in NAMES:
            assert again[n].count(n) == 1, n

        command.downgrade(cfg, "-1")
        down = _names(engine)
        assert not any(n in down[n] for n in NAMES)
        assert "transactions_idr" not in _views(engine)
        assert _col(engine, "fx_rate_cache", "rate_effective_date") is None
        assert _col(engine, "accounts", "currency")[0] == "YES"
        assert "cashflow_transactions" in _views(engine)
        tx_cols = _columns(engine, "transactions")
        assert _columns(engine, "cashflow_transactions") == tx_cols
        assert _counts(engine) == before

        command.upgrade(cfg, REV_020)
        assert "transactions_idr" in _views(engine)
    finally:
        engine.dispose()


def _assert_rolled_back(engine):
    assert _scalar(engine, "SELECT version_num FROM alembic_version") == PRE_020
    assert "ck_accounts_currency" not in _names(engine)["ck_accounts_currency"]
    assert "transactions_idr" not in _views(engine)


def test_020_preflight_aborts_on_out_of_set_currency(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_020)
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as c:
            acc = c.execute(
                text("INSERT INTO accounts (name, type, currency) VALUES ('ZZ42 mig eur', 'liquid', 'EUR') RETURNING id")
            ).scalar()
        with pytest.raises(RuntimeError) as exc:
            command.upgrade(cfg, REV_020)
        msg = str(exc.value)
        assert "1 accounts" in msg and str(acc) in msg
        assert "ZZ42" not in msg
        _assert_rolled_back(engine)
    finally:
        engine.dispose()


def test_020_preflight_aborts_on_tx_account_mismatch(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_020)
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as c:
            acc = c.execute(
                text("INSERT INTO accounts (name, type, currency) VALUES ('ZZ42 mig idr', 'liquid', 'IDR') RETURNING id")
            ).scalar()
            tx = _seed_tx(c, acc, "USD", "-12.50")
        with pytest.raises(RuntimeError) as exc:
            command.upgrade(cfg, REV_020)
        msg = str(exc.value)
        assert str(tx) in msg
        assert "ZZ42" not in msg and "12.5" not in msg
        _assert_rolled_back(engine)
    finally:
        engine.dispose()


def test_020_fresh_empty_db_upgrades_twice(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, REV_020)
    command.stamp(cfg, PRE_020)
    command.upgrade(cfg, REV_020)
