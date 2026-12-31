"""Migrations 021 to 023 keep every existing value and add only what they say.

Runs only against per-process scratch databases `monai_test_closezero_<token>`, created and
dropped on the same server as conftest's guarded DATABASE_URL. Never touches `monai` or
`monai_test`. All values are synthetic. test_convert_platform_to_usd.py uses the scratch helpers.
"""
import ast
import json
import os
import secrets
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[2]
REV_020 = "c4f2a8e61d93"
REV_021 = "e3b7a91c5d42"
REV_022 = "b8d4e2f09a17"
FLOOR = date(2026, 2, 7)
SCRATCH_PREFIX = "monai_test_closezero"
TOKEN = secrets.token_hex(4)  # per-process: concurrent runs must not FORCE-drop each other
WIPE = (
    "TRUNCATE closed_positions, portfolio_events, holdings, portfolio_value_history, "
    "fx_rate_cache, audit_log, transactions, accounts, platforms RESTART IDENTITY CASCADE"
)
TABLES_SQL = text("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")


def _cfg(url: str):
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.attributes["sqlalchemy.url"] = url  # raw string, never str(URL)
    return cfg, command


class _Scratch:
    """Create `<prefix>_<token>_<tag>` at a revision; drop it on exit."""

    def __init__(self, tag: str, revision: str):
        self.name = f"{SCRATCH_PREFIX}_{TOKEN}_{tag}"
        self.revision = revision
        base = make_url(os.environ["DATABASE_URL"])
        assert base.database != "monai" and self.name != "monai"
        self.base = base
        self.admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
        self.url = base.set(database=self.name).render_as_string(hide_password=False)

    def __enter__(self):
        self._drop()
        with self.admin.connect() as c:
            c.execute(text(f'CREATE DATABASE "{self.name}"'))
        mp = pytest.MonkeyPatch()
        mp.setattr("logging.config.fileConfig", lambda *a, **k: None)
        try:
            cfg, command = _cfg(self.url)
            command.upgrade(cfg, self.revision)
        finally:
            mp.undo()
        self.engine = create_engine(self.url)
        return self

    def __exit__(self, *exc):
        self.engine.dispose()
        self._drop()
        self.admin.dispose()

    def _drop(self):
        with self.admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))


def _own(c) -> tuple[str, str]:
    """Owner column and value for raw inserts: _seed also runs at revisions before 026 (no owner column)."""
    has = c.execute(text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'platforms' AND column_name = 'owner_user_id'")).scalar()
    return (", owner_user_id", ", (SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1)") if has else ("", "")


def _seed(eng) -> dict:
    ids: dict = {}
    with eng.begin() as c:
        oc, ov = _own(c)
        def q(sql, **p):
            return c.execute(text(sql), p).scalar()

        plat = q(f"INSERT INTO platforms (name, kind{oc}) VALUES ('zzcz-plat', 'exchange'{ov}) RETURNING id")
        acct = q(f"INSERT INTO accounts (name, type, currency{oc}) VALUES ('zzcz-acc', 'liquid', 'IDR'{ov}) RETURNING id")
        ids["plat"] = plat

        def holding(letter, ticker, qty, avg="0", ccy="IDR", asset_type=None):
            ids[letter] = q(
                "INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id) "
                "VALUES (:t, :q, :a, :c, :at, :p) RETURNING id",
                t=ticker, q=qty, a=avg, c=ccy, at=asset_type, p=plat,
            )
            ids[f"{letter}_ticker"] = ticker

        def ev(ticker, kind, qty, price, day, ccy="IDR", tx=None):
            return q(
                "INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, currency, transaction_id) "
                "VALUES (:d, :t, :k, :q, :pr, :p, :c, :tx) RETURNING id",
                d=day, t=ticker, k=kind, q=qty, pr=price, p=plat, c=ccy, tx=tx,
            )

        # A: IDR, sells to zero, a dividend, a linked cash transaction. Realized 80 + 50 + 180 = 310.
        holding("A", "ZZCZA", "0")
        ev("ZZCZA", "buy", "10", "100", "2026-01-05")
        ev("ZZCZA", "sell", "4", "120", "2026-02-05")
        ev("ZZCZA", "dividend", "1", "50", "2026-02-10")
        ids["A_tx"] = q(
            "INSERT INTO transactions (date, amount, currency, account_id, is_transfer, category) "
            "VALUES ('2026-03-05 10:00', 780, 'IDR', :a, true, 'Investment') RETURNING id", a=acct,
        )
        ev("ZZCZA", "sell", "6", "130", "2026-03-05", tx=ids["A_tx"])

        # B: USD, zero, exact-date cached rates. Realized (12*16000 - 10*15000) * 5 = 210000.
        holding("B", "ZZCZB", "0", ccy="USD")
        for day, rate in (("2026-01-10", "15000"), ("2026-02-10", "16000")):
            c.execute(text(
                "INSERT INTO fx_rate_cache (rate_date, base_currency, quote_currency, rate, source) "
                "VALUES (:d, 'USD', 'IDR', :r, 'zzcz')"), {"d": day, "r": rate})
        ev("ZZCZB", "buy", "5", "10", "2026-01-10", ccy="USD")
        ev("ZZCZB", "sell", "5", "12", "2026-02-10", ccy="USD")

        # C: zero row, a dividend but no sell.
        holding("C", "ZZCZC", "0")
        ev("ZZCZC", "dividend", "1", "20", "2026-01-15")
        # D: zero row whose ledger went negative first.
        holding("D", "ZZCZD", "0")
        ev("ZZCZD", "sell", "2", "10", "2026-01-01")
        ev("ZZCZD", "buy", "2", "10", "2026-01-02")
        # E: zero row hand-edited while the ledger sums to 3 (a recompute would overwrite it).
        holding("E", "ZZCZE", "0", avg="7")
        ev("ZZCZE", "buy", "5", "7", "2026-01-03")
        ev("ZZCZE", "sell", "2", "8", "2026-01-04")
        # F: dust.
        holding("F", "ZZCZF", "0.00000001", avg="9")
        ev("ZZCZF", "buy", "1", "9", "2026-01-06")
        ev("ZZCZF", "sell", "0.99999999", "9", "2026-01-07")
        # G: CASH zero row with a deposit.
        holding("G", "CASH", "0", asset_type="cash")
        ev("CASH", "deposit", "100", "1", "2026-01-08")
        # H: empty zero row.
        holding("H", "ZZCZH", "0")
        # I: open position with a partial sell.
        holding("I", "ZZCZI", "3", avg="50")
        ev("ZZCZI", "buy", "5", "50", "2026-01-09")
        ev("ZZCZI", "sell", "2", "60", "2026-01-12")

        c.execute(text(
            f"INSERT INTO portfolio_value_history (snapshot_date, ticker, quantity, market_value, cost_basis, currency, platform_id{oc}) "
            f"VALUES (:d, 'ZZCZI', 3, 150, 150, 'IDR', :p{ov})"), {"d": FLOOR, "p": plat})
    return ids


def _dump(eng) -> dict[str, list[str]]:
    """Every public table as sorted jsonb text rows: equality means byte-identical."""
    with eng.connect() as c:
        names = sorted(r[0] for r in c.execute(TABLES_SQL))
        return {
            n: sorted(r[0] for r in c.execute(text(f'SELECT to_jsonb(t)::text FROM "{n}" t')))
            for n in names
        }


def _rows(eng, table: str, where: str, **p) -> list[str]:
    with eng.connect() as c:
        return sorted(r[0] for r in c.execute(text(f'SELECT to_jsonb(t)::text FROM "{table}" t WHERE {where}'), p))


def _session(eng):
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


# --- boot: nothing runs, nothing blocks -------------------------------------------------


def test_boot_ignores_zero_rows():
    with _Scratch("boot", REV_020) as s:
        _seed(s.engine)  # zero rows, dust, CASH and an empty row, all at revision 020
        with s.engine.connect() as c:
            assert c.execute(text("SELECT to_regclass('closed_positions')")).scalar() is None
        before = _dump(s.engine)
        mp = pytest.MonkeyPatch()
        mp.setattr("logging.config.fileConfig", lambda *a, **k: None)
        try:
            cfg, command = _cfg(s.url)
            command.upgrade(cfg, REV_021)  # no flag, no environment variable
        finally:
            mp.undo()
        after = _dump(s.engine)
        assert after.pop("closed_positions") == []
        before.pop("alembic_version"), after.pop("alembic_version")
        assert after == before


def test_021_is_table_only():
    tree = ast.parse((REPO_ROOT / "alembic" / "versions" / "021_closed_positions.py").read_text())
    for node in ast.walk(tree):
        assert not isinstance(node, ast.Raise)
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("environ", "getenv", "execute")
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] == "backend" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "backend"


def _strip(dump: dict, table: str, col: str) -> list[str]:
    return sorted(json.dumps({k: v for k, v in json.loads(r).items() if k != col}, sort_keys=True) for r in dump[table])


def test_022_keeps_every_value():
    with _Scratch("r022", REV_021) as s:
        _seed(s.engine)
        with s.engine.begin() as c:
            oc, ov = _own(c)
            c.execute(text(f"INSERT INTO platforms (name, kind{oc}) VALUES ('zzcz-other', 'broker'{ov})"))
        before = _dump(s.engine)
        with s.engine.connect() as c:
            prices = {r[0]: r[1] for r in c.execute(text("SELECT id, price FROM portfolio_events"))}
        mp = pytest.MonkeyPatch()
        mp.setattr("logging.config.fileConfig", lambda *a, **k: None)
        try:
            cfg, command = _cfg(s.url)
            command.upgrade(cfg, REV_022)
        finally:
            mp.undo()
        after = _dump(s.engine)
        with s.engine.connect() as c:
            new_prices = {r[0]: r[1] for r in c.execute(text("SELECT id, price FROM portfolio_events"))}
            currencies = [r[0] for r in c.execute(text("SELECT currency FROM platforms"))]
        assert prices and new_prices == prices
        assert currencies and set(currencies) == {"IDR"}
        for t in before:
            if t in ("alembic_version", "portfolio_events", "platforms"):
                continue
            assert after[t] == before[t], t
        assert _strip(after, "portfolio_events", "price") == _strip(before, "portfolio_events", "price")
        assert _strip(after, "platforms", "currency") == _strip(before, "platforms", "currency")


def test_022_alters_types_only():
    path = next((REPO_ROOT / "alembic" / "versions").glob("022_*.py"))
    for node in ast.walk(ast.parse(path.read_text())):
        assert not isinstance(node, ast.Raise)
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("environ", "getenv", "execute")
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] == "backend" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "backend"


def test_023_keeps_every_value():
    with _Scratch("r023", REV_022) as s:
        _seed(s.engine)
        before = _dump(s.engine)
        mp = pytest.MonkeyPatch()
        mp.setattr("logging.config.fileConfig", lambda *a, **k: None)
        try:
            cfg, command = _cfg(s.url)
            # 023 only: later migrations may seed rows (024 adds a category).
            command.upgrade(cfg, "d7e2c5a81f04")
        finally:
            mp.undo()
        after = _dump(s.engine)
        assert before["portfolio_events"]
        for t in before:
            if t not in ("alembic_version", "portfolio_events"):
                assert after[t] == before[t], t
        stripped = sorted(
            json.dumps({k: v for k, v in json.loads(r).items() if k not in ("fee", "fee_kind")}, sort_keys=True)
            for r in after["portfolio_events"]
        )
        assert stripped == sorted(json.dumps(json.loads(r), sort_keys=True) for r in before["portfolio_events"])
        assert all(json.loads(r)["fee"] is None and json.loads(r)["fee_kind"] is None for r in after["portfolio_events"])
        with s.engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM pg_constraint WHERE conname = 'ck_portfolio_events_fee'")).scalar() == 1


def test_023_check_allows_only_a_complete_fee():
    with _Scratch("r023c", "head") as s:
        _seed(s.engine)
        def insert(fee, kind):
            with s.engine.begin() as c:
                c.execute(text(
                    "INSERT INTO portfolio_events (date, ticker, event_type, quantity, price, platform_id, fee, fee_kind) "
                    "SELECT '2026-01-01', 'ZZCZX', 'buy', 1, 1, id, :f, :k FROM platforms LIMIT 1"), {"f": fee, "k": kind})
        insert(None, None)
        insert("0.5", "coin")
        insert("2", "cash")
        for bad in (("0.5", None), (None, "coin"), ("0", "coin"), ("-1", "cash"), ("1", "zz")):
            with pytest.raises(Exception, match="ck_portfolio_events_fee"):
                insert(*bad)


def test_023_adds_columns_only():
    path = next((REPO_ROOT / "alembic" / "versions").glob("023_*.py"))
    for node in ast.walk(ast.parse(path.read_text())):
        assert not isinstance(node, ast.Raise)
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("environ", "getenv", "execute")
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] == "backend" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "backend"
