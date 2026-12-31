"""Tests for migration 026 (ownership columns, backfill to the admin, per-owner names).

Runs against a per-process scratch DB `monai_test_mig026_<token>`, created and dropped on the
same server as conftest's guarded DATABASE_URL. Never touches the live `monai`. All values are
synthetic, and expected numbers are derived at runtime, never hardcoded.
"""
import os
import secrets
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_026 = "5b1f8d3a6c92"
ARM = "MONAI_OWNERSHIP_026_APPLY"
SCRATCH_DB = f"monai_test_mig026_{secrets.token_hex(4)}"  # per-process: concurrent runs must not FORCE-drop each other

# (table, column) pairs 026 makes NOT NULL and fills with the admin.
OWNER_ROOTS = [
    ("accounts", "owner_user_id"),
    ("platforms", "owner_user_id"),
    ("threads", "user_id"),
    ("closed_positions", "owner_user_id"),
    ("portfolio_value_history", "owner_user_id"),
    ("net_worth_corrections", "owner_user_id"),
    ("proposals", "created_by_user_id"),
]
# ON DELETE RESTRICT ('r') versus SET NULL ('n') on the user foreign keys.
EXPECTED_FKS = {
    **{key: "r" for key in OWNER_ROOTS},
    ("price_cache", "owner_user_id"): "r",
    ("audit_log", "user_id"): "n",
    ("transactions", "created_by_user_id"): "n",
    ("transactions", "updated_by_user_id"): "n",
    ("proposals", "decided_by_user_id"): "n",
}

COUNTS_SQL = text(
    "SELECT table_name, (xpath('/row/c/text()', query_to_xml("
    "format('select count(*) as c from %I.%I', table_schema, table_name), "
    "false, true, '')))[1]::text::bigint AS n "
    "FROM information_schema.tables "
    "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1"
)


def _counts(engine) -> dict[str, int]:
    with engine.connect() as c:
        return {name: n for name, n in c.execute(COUNTS_SQL)}


def _cfg(url: str):
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.attributes["sqlalchemy.url"] = url  # raw string, never str(URL)
    return cfg, command


def _rev_026(cfg) -> str:
    """The revision that follows PRE_026, or "head" while none exists (RED fails on an assertion)."""
    from alembic.script import ScriptDirectory

    for script in ScriptDirectory.from_config(cfg).walk_revisions():
        if script.down_revision == PRE_026:
            return script.revision
    return "head"


@pytest.fixture()
def scratch_url(monkeypatch):
    monkeypatch.setattr("logging.config.fileConfig", lambda *a, **k: None)
    monkeypatch.delenv("MONAI_ADMIN_USERNAME", raising=False)
    base = make_url(os.environ["DATABASE_URL"])
    assert base.database != "monai" and SCRATCH_DB != "monai"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
        yield base.set(database=SCRATCH_DB).render_as_string(hide_password=False)
    finally:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        admin.dispose()


def _scalar(engine, sql: str, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def _has_column(engine, table: str, column: str) -> bool:
    return bool(
        _scalar(
            engine,
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c",
            t=table, c=column,
        )
    )


def _admin_id(engine) -> int:
    return _scalar(engine, "SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1")


def _second_user(engine) -> int:
    with engine.begin() as c:
        return c.execute(
            text("INSERT INTO users (username) VALUES (:u) RETURNING id"),
            {"u": f"sam_{secrets.token_hex(3)}"},
        ).scalar_one()


def _name_uniques(engine, table: str) -> list[tuple[str, list[str]]]:
    """Every unique index on `table` (constraint-backed included) whose key columns include `name`."""
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT ic.relname, array_agg(a.attname ORDER BY k.ord) "
                "FROM pg_index i "
                "JOIN pg_class ic ON ic.oid = i.indexrelid "
                "JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) ON true "
                "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
                "WHERE i.indrelid = to_regclass(:t) AND i.indisunique "
                "GROUP BY ic.relname HAVING bool_or(a.attname = 'name') ORDER BY 1"
            ),
            {"t": table},
        ).all()
    return [(name, list(cols)) for name, cols in rows]


def _seed(engine, *, acct_name=None, merchant="zz47-merchant", note="zz47-note", amount="12.34") -> dict:
    """Synthetic rows in every table 026 assigns, on a database at PRE_026."""
    tag = secrets.token_hex(3)
    ids: dict = {"tag": tag, "acct_name": acct_name or f"zz47-acct-{tag}"}
    with engine.begin() as c:
        def one(sql, **p):
            return c.execute(text(sql), p).scalar_one()

        ids["idr"] = one(
            "INSERT INTO accounts (name, type, currency) VALUES (:n, 'liquid', 'IDR') RETURNING id",
            n=ids["acct_name"],
        )
        ids["usd"] = one(
            "INSERT INTO accounts (name, type, currency) VALUES (:n, 'liquid', 'USD') RETURNING id",
            n=f"zz47-usd-{tag}",
        )
        ids["plat"] = one(
            "INSERT INTO platforms (name, kind, currency) VALUES (:n, 'broker', 'IDR') RETURNING id",
            n=f"zz47-plat-{tag}",
        )
        c.execute(
            text("INSERT INTO platforms (name, kind, currency) VALUES (:n, 'broker', 'IDR')"),
            {"n": f"zz47-plat2-{tag}"},
        )
        c.execute(text("INSERT INTO threads (id, title) VALUES (:i, 'zz47')"), {"i": uuid.uuid4()})
        c.execute(
            text(
                "INSERT INTO closed_positions (ticker, platform_id, realized_pnl, close_date) "
                "VALUES ('ZZ47', :p, 1.00, :d)"
            ),
            {"p": ids["plat"], "d": date.today()},
        )
        c.execute(
            text(
                "INSERT INTO portfolio_value_history "
                "(snapshot_date, ticker, quantity, market_value, cost_basis, currency, platform_id) "
                "VALUES (:d, 'ZZ47', 1, 1.00, 1.00, 'IDR', :p)"
            ),
            {"d": date.today(), "p": ids["plat"]},
        )
        c.execute(
            text(
                "INSERT INTO net_worth_corrections (source, orig_account, date, amount) "
                "VALUES ('zz47_src', 'zz47', :d, 1.00)"
            ),
            {"d": date.today()},
        )
        for source in ("manual", "yfinance"):
            c.execute(
                text("INSERT INTO price_cache (ticker, price, currency, source) VALUES ('ZZ47', 1.00, 'IDR', :s)"),
                {"s": source},
            )
        for i, status in enumerate(("pending", "confirmed", "rejected", "expired", "superseded")):
            c.execute(
                text(
                    "INSERT INTO proposals (id, token, operation, payload, status, channel, expires_at) "
                    "VALUES (gen_random_uuid(), :tok, 'add_transaction', '{}', :s, 'chat', now() + interval '1 day')"
                ),
                {"tok": f"zz47-{tag}-{i}", "s": status},
            )
        c.execute(text("INSERT INTO audit_log (entity, entity_id, operation) VALUES ('zz47', 1, 'seed')"))
        for account, currency in ((ids["idr"], "IDR"), (ids["usd"], "USD")):
            c.execute(
                text(
                    "INSERT INTO transactions (date, amount, currency, merchant, notes, account_id, is_transfer) "
                    "VALUES (now(), :a, :c, :m, :n, :acc, false)"
                ),
                {"a": amount, "c": currency, "m": merchant, "n": note, "acc": account},
            )
    return ids


def _fk_actions(engine) -> dict[tuple[str, str], str]:
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT c.conrelid::regclass::text, a.attname, c.confdeltype::text "
                "FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                "WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass"
            )
        ).all()
    # 025's own tables (sessions, user_tokens, account_members) cascade and are not 026's.
    return {(t, col): d for t, col, d in rows if t not in ("sessions", "user_tokens", "account_members")}


def test_026_armed_assigns_everything_to_admin(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        before = _counts(engine)
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))

        assert _has_column(engine, "accounts", "owner_user_id")
        admin = _admin_id(engine)
        for table, col in OWNER_ROOTS:
            nullable = _scalar(
                engine,
                "SELECT is_nullable FROM information_schema.columns WHERE table_name = :t AND column_name = :c",
                t=table, c=col,
            )
            assert nullable == "NO", (table, col)
            assert _scalar(engine, f"SELECT count(*) FROM {table}") > 0, table
            assert _scalar(engine, f"SELECT count(*) FROM {table} WHERE {col} IS DISTINCT FROM :a", a=admin) == 0

        # manual prices belong to the admin, fetched ones stay global
        assert _scalar(engine, "SELECT count(*) FROM price_cache WHERE source = 'manual'") > 0
        assert _scalar(
            engine, "SELECT count(*) FROM price_cache WHERE source = 'manual' AND owner_user_id IS DISTINCT FROM :a", a=admin
        ) == 0
        assert _scalar(engine, "SELECT count(*) FROM price_cache WHERE source <> 'manual' AND owner_user_id IS NOT NULL") == 0

        # proposals: creator everywhere, decider only where a person decided, scope empty
        decided = "status IN ('confirmed','rejected')"
        assert _scalar(engine, f"SELECT count(*) FROM proposals WHERE {decided}") > 0
        assert _scalar(
            engine, f"SELECT count(*) FROM proposals WHERE {decided} AND decided_by_user_id IS DISTINCT FROM :a", a=admin
        ) == 0
        assert _scalar(engine, f"SELECT count(*) FROM proposals WHERE NOT ({decided}) AND decided_by_user_id IS NOT NULL") == 0
        assert _scalar(engine, "SELECT count(*) FROM proposals WHERE scope_account_ids <> '{}'") == 0

        # history: the audit actor and the transaction creator are the admin, no edits yet
        assert _scalar(engine, "SELECT count(*) FROM audit_log WHERE user_id IS DISTINCT FROM :a", a=admin) == 0
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE created_by_user_id IS DISTINCT FROM :a", a=admin) == 0
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE updated_by_user_id IS NOT NULL") == 0
        for table, col in (("audit_log", "user_id"), ("transactions", "created_by_user_id"), ("transactions", "updated_by_user_id")):
            assert _scalar(
                engine,
                "SELECT is_nullable FROM information_schema.columns WHERE table_name = :t AND column_name = :c",
                t=table, c=col,
            ) == "YES"

        assert _counts(engine) == before
        assert _fk_actions(engine) == EXPECTED_FKS
    finally:
        engine.dispose()


def test_026_name_uniqueness_is_per_owner(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))

        assert _name_uniques(engine, "accounts") == [("uq_accounts_owner_name", ["owner_user_id", "name"])]
        assert _name_uniques(engine, "platforms") == [("uq_platforms_owner_name", ["owner_user_id", "name"])]
        assert _scalar(engine, "SELECT count(*) FROM pg_constraint WHERE conname = 'uq_accounts_id_currency'") == 1

        admin, other = _admin_id(engine), _second_user(engine)
        acct = "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES (:n, 'liquid', 'IDR', :o)"
        plat = "INSERT INTO platforms (name, kind, currency, owner_user_id) VALUES (:n, 'broker', 'IDR', :o)"
        for sql in (acct, plat):
            with engine.begin() as c:
                c.execute(text(sql), {"n": "zz47-same", "o": admin})
                c.execute(text(sql), {"n": "zz47-same", "o": other})
            with pytest.raises(IntegrityError):
                with engine.begin() as c:
                    c.execute(text(sql), {"n": "zz47-same", "o": admin})
            with engine.begin() as c:  # exact equality only: case-insensitive is Phase 49
                c.execute(text(sql), {"n": "Zz47-Same", "o": admin})
            with pytest.raises(IntegrityError):  # a NULL owner cannot dodge the unique
                with engine.begin() as c:
                    c.execute(text(sql), {"n": "zz47-null", "o": None})
    finally:
        engine.dispose()


def test_026_monai_test_has_per_owner_uniques():
    from backend.db import engine

    assert _name_uniques(engine, "accounts") == [("uq_accounts_owner_name", ["owner_user_id", "name"])]
    assert _name_uniques(engine, "platforms") == [("uq_platforms_owner_name", ["owner_user_id", "name"])]


def _index_names(engine, table: str) -> set[str]:
    with engine.connect() as c:
        return {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = :t"), {"t": table})}


def _constraint_names(engine, table: str) -> set[str]:
    return {
        r[0]
        for r in engine.connect().execute(
            text("SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"), {"t": table}
        )
    }


def test_026_unarmed_with_data_rolls_back(scratch_url, monkeypatch, capsys):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        tag = secrets.token_hex(3)
        secrets_seen = (f"zz47-secret-{tag}", f"zz47-merchant-{tag}", f"zz47-note-{tag}")
        _seed(engine, acct_name=secrets_seen[0], merchant=secrets_seen[1], note=secrets_seen[2], amount="123457.89")
        before = _counts(engine)
        capsys.readouterr()
        monkeypatch.delenv(ARM, raising=False)
        with pytest.raises(RuntimeError, match="DRY RUN"):
            command.upgrade(cfg, _rev_026(cfg))
        out = capsys.readouterr().out

        assert _scalar(engine, "SELECT version_num FROM alembic_version") == PRE_026
        assert not _has_column(engine, "accounts", "owner_user_id")
        assert _counts(engine) == before
        assert "ix_accounts_name" in _index_names(engine, "accounts")
        assert "ix_platforms_name" in _index_names(engine, "platforms")
        assert "platforms_name_key" in _constraint_names(engine, "platforms")

        assert "Ownership 026" in out
        assert "accounts.owner_user_id:" in out and "threads.user_id:" in out
        assert "transactions with no account:" in out
        assert "uniqueness accounts:" in out and "uniqueness platforms:" in out
        for private in (*secrets_seen, "123457"):
            assert private not in out
    finally:
        engine.dispose()


def test_026_fresh_empty_db_boots_unarmed(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as c:  # 014's local fixture rows model a clone without that file
            c.execute(text("DELETE FROM net_worth_corrections"))
            c.execute(text("DELETE FROM audit_log"))
        for table in {t for t, _ in OWNER_ROOTS} | {"price_cache", "audit_log", "transactions"}:
            assert _scalar(engine, f"SELECT count(*) FROM {table}") == 0, table

        monkeypatch.delenv(ARM, raising=False)
        command.upgrade(cfg, _rev_026(cfg))  # must not raise

        assert _scalar(engine, "SELECT version_num FROM alembic_version") != PRE_026
        assert _has_column(engine, "accounts", "owner_user_id")
        for table, col in OWNER_ROOTS:
            assert _scalar(
                engine,
                "SELECT is_nullable FROM information_schema.columns WHERE table_name = :t AND column_name = :c",
                t=table, c=col,
            ) == "NO", (table, col)
        assert _name_uniques(engine, "accounts") == [("uq_accounts_owner_name", ["owner_user_id", "name"])]
        assert _name_uniques(engine, "platforms") == [("uq_platforms_owner_name", ["owner_user_id", "name"])]
        for view in ("transactions_idr", "cashflow_transactions"):
            assert _has_column(engine, view, "created_by_user_id") and _has_column(engine, view, "updated_by_user_id")
    finally:
        engine.dispose()


def test_026_second_run_is_noop(scratch_url, monkeypatch, capsys):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))
        with engine.begin() as c:  # a system job's row, written after 026
            system_id = c.execute(
                text("INSERT INTO audit_log (entity, entity_id, operation) VALUES ('zz47', 2, 'job') RETURNING id")
            ).scalar_one()
        counts = _counts(engine)

        for armed in (False, True):
            if armed:
                monkeypatch.setenv(ARM, "1")
            else:
                monkeypatch.delenv(ARM, raising=False)
            command.stamp(cfg, PRE_026)
            capsys.readouterr()
            command.upgrade(cfg, _rev_026(cfg))  # must not raise
            assert "total rows assigned: 0" in capsys.readouterr().out
            assert _counts(engine) == counts
            assert _scalar(engine, "SELECT user_id FROM audit_log WHERE id = :i", i=system_id) is None
    finally:
        engine.dispose()


def test_026_report_is_stable(scratch_url, monkeypatch, capsys):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        monkeypatch.delenv(ARM, raising=False)
        reports = []
        for _ in range(2):
            capsys.readouterr()
            with pytest.raises(RuntimeError, match="DRY RUN"):
                command.upgrade(cfg, _rev_026(cfg))
            reports.append(capsys.readouterr().out)
        assert reports[0] == reports[1] and "Ownership 026" in reports[0]
    finally:
        engine.dispose()


MIGRATION_PATH = REPO_ROOT / "alembic" / "versions" / "026_ownership_backfill.py"
UNASSIGNED = {"IDR": "Unassigned (upgrade)", "USD": "Unassigned (upgrade) USD"}


def _seed_orphans(engine, **per_currency: int) -> list[int]:
    """Transactions with no account, e.g. IDR=2, USD=1; returns their ids."""
    ids = []
    with engine.begin() as c:
        for currency, n in per_currency.items():
            for i in range(n):
                ids.append(
                    c.execute(
                        text(
                            "INSERT INTO transactions (date, amount, currency, is_transfer) "
                            "VALUES (now(), :a, :c, false) RETURNING id"
                        ),
                        {"a": f"{7 + i}.25", "c": currency},
                    ).scalar_one()
                )
    return ids


def _columns(engine, table: str) -> list[str]:
    with engine.connect() as c:
        return [
            r[0]
            for r in c.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t ORDER BY ordinal_position"
                ),
                {"t": table},
            )
        ]


def test_026_rehomes_orphans_per_currency(scratch_url, monkeypatch, capsys):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        orphans = _seed_orphans(engine, IDR=2, USD=1)
        before = _counts(engine)

        monkeypatch.delenv(ARM, raising=False)
        capsys.readouterr()
        with pytest.raises(RuntimeError, match="DRY RUN"):
            command.upgrade(cfg, _rev_026(cfg))
        assert "transactions with no account: 3 (IDR 2, USD 1)" in capsys.readouterr().out

        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))
        admin = _admin_id(engine)
        with engine.connect() as c:
            homes = c.execute(
                text(
                    "SELECT t.currency, a.name, a.type, a.currency, a.owner_user_id FROM transactions t "
                    "JOIN accounts a ON a.id = t.account_id WHERE t.id = ANY(:ids) ORDER BY t.id"
                ),
                {"ids": orphans},
            ).all()
        assert len(homes) == 3, "an orphan kept a NULL account_id"
        for tx_currency, name, kind, acct_currency, owner in homes:
            assert (name, kind, acct_currency, owner) == (UNASSIGNED[tx_currency], "liquid", tx_currency, admin)

        after = _counts(engine)
        delta = {t: after[t] - before[t] for t in after if after[t] != before[t]}
        assert delta == {"accounts": 2, "audit_log": 3}
        with engine.connect() as c:
            rows = c.execute(
                text(
                    "SELECT entity_id, before, after FROM audit_log WHERE operation = 'rehome_026' "
                    "AND entity = 'transaction' ORDER BY entity_id"
                )
            ).all()
            bad_types = c.execute(
                text(
                    "SELECT count(*) FROM audit_log a, jsonb_each(a.after) e WHERE a.operation = 'rehome_026' "
                    "AND jsonb_typeof(e.value) NOT IN ('string', 'number', 'null')"
                )
            ).scalar()
        assert [r[0] for r in rows] == sorted(orphans)
        assert all(r[1] == {"account_id": None} and set(r[2]) == {"account_id", "account"} for r in rows)
        assert bad_types == 0
    finally:
        engine.dispose()


def test_026_rehome_creates_only_needed_currencies(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        _seed_orphans(engine, IDR=2)
        before = _counts(engine)
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))
        assert _scalar(engine, "SELECT count(*) FROM accounts WHERE name LIKE 'Unassigned (upgrade)%'") == 1
        assert _counts(engine)["accounts"] == before["accounts"] + 1
        assert _scalar(engine, "SELECT count(*) FROM transactions WHERE account_id IS NULL") == 0
    finally:
        engine.dispose()


def test_026_admin_numbers_unchanged(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        _seed_orphans(engine, IDR=2, USD=1)

        def snapshot():
            with engine.connect() as c:
                q = lambda sql: [tuple(r) for r in c.execute(text(sql))]  # noqa: E731
                return {
                    "months": q(
                        "SELECT date_trunc('month', date), sum(amount_idr) FROM cashflow_transactions GROUP BY 1 ORDER BY 1"
                    ),
                    "accounts": q(
                        "SELECT account_id, sum(amount) FROM transactions WHERE account_id IS NOT NULL GROUP BY 1 ORDER BY 1"
                    ),
                    "orphans": q("SELECT currency, sum(amount) FROM transactions WHERE account_id IS NULL GROUP BY 1 ORDER BY 1"),
                    "values": q("SELECT snapshot_date, sum(market_value) FROM portfolio_value_history GROUP BY 1 ORDER BY 1"),
                    "pnl": q("SELECT sum(realized_pnl) FROM closed_positions"),
                    "corrections": q("SELECT sum(amount) FROM net_worth_corrections"),
                }

        pre = snapshot()
        pre_accounts = {r[0] for r in pre["accounts"]}
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))
        post = snapshot()

        for key in ("months", "values", "pnl", "corrections"):
            assert post[key] == pre[key], key
        assert [r for r in post["accounts"] if r[0] in pre_accounts] == pre["accounts"]
        with engine.connect() as c:
            rehomed = [
                tuple(r)
                for r in c.execute(
                    text(
                        "SELECT a.currency, sum(t.amount) FROM transactions t JOIN accounts a ON a.id = t.account_id "
                        "WHERE a.name LIKE 'Unassigned (upgrade)%' GROUP BY 1 ORDER BY 1"
                    )
                )
            ]
        assert rehomed == pre["orphans"]
        assert post["orphans"] == []
    finally:
        engine.dispose()


def test_026_downgrade_refuses_shared_names(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        pre_views = {v: _columns(engine, v) for v in ("transactions_idr", "cashflow_transactions")}
        monkeypatch.setenv(ARM, "1")
        rev = _rev_026(cfg)
        command.upgrade(cfg, rev)
        admin, other = _admin_id(engine), _second_user(engine)
        acct = "INSERT INTO accounts (name, type, currency, owner_user_id) VALUES ('zz47-shared', 'liquid', 'IDR', :o)"
        with engine.begin() as c:
            c.execute(text(acct), {"o": admin})
            c.execute(text(acct), {"o": other})

        with pytest.raises(RuntimeError, match="share"):
            command.downgrade(cfg, PRE_026)
        assert _scalar(engine, "SELECT version_num FROM alembic_version") == rev
        assert _scalar(engine, "SELECT count(*) FROM accounts WHERE name = 'zz47-shared'") == 2

        with engine.begin() as c:
            c.execute(text("DELETE FROM accounts WHERE owner_user_id = :o"), {"o": other})
            c.execute(text("DELETE FROM users WHERE id = :o"), {"o": other})
        counts = _counts(engine)
        command.downgrade(cfg, PRE_026)
        assert _scalar(engine, "SELECT version_num FROM alembic_version") == PRE_026
        assert "ix_accounts_name" in _index_names(engine, "accounts")
        assert "ix_platforms_name" in _index_names(engine, "platforms")
        assert "platforms_name_key" in _constraint_names(engine, "platforms")
        assert not _has_column(engine, "accounts", "owner_user_id")
        assert not _has_column(engine, "transactions", "created_by_user_id")
        assert {v: _columns(engine, v) for v in pre_views} == pre_views
        assert _counts(engine) == counts
    finally:
        engine.dispose()


def test_026_imports_nothing_from_backend():
    import ast

    tree = ast.parse(MIGRATION_PATH.read_text())
    modules = [
        n.module or "" if isinstance(n, ast.ImportFrom) else a.name
        for n in ast.walk(tree)
        if isinstance(n, (ast.Import, ast.ImportFrom))
        for a in (n.names if isinstance(n, ast.Import) else [None])
    ]
    assert modules and not [m for m in modules if m.split(".")[0] == "backend"]


def test_026_views_keep_their_shape(scratch_url, monkeypatch):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_026)
    engine = create_engine(scratch_url)
    try:
        _seed(engine)
        _seed_orphans(engine, IDR=1)
        cashflow_before = _scalar(engine, "SELECT count(*) FROM cashflow_transactions")
        monkeypatch.setenv(ARM, "1")
        command.upgrade(cfg, _rev_026(cfg))
        tx = _columns(engine, "transactions")
        assert _columns(engine, "transactions_idr") == tx + ["amount_idr", "fx_rate", "fx_rate_date"]
        assert _columns(engine, "cashflow_transactions") == _columns(engine, "transactions_idr")
        assert _scalar(engine, "SELECT count(*) FROM cashflow_transactions") == cashflow_before
    finally:
        engine.dispose()
