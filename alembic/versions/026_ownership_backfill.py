"""Ownership: owner and actor columns, backfill to the admin, per-owner names

Revision ID: a78c8bde2f26
Revises: 5b1f8d3a6c92
Create Date: 2026-12-02

Gives every root row an owner and assigns everything that exists today to the admin (the one
user 025 created). Reads stay unscoped in this phase; only the schema and the stamps change.

Owner roots (NOT NULL after the backfill, FK to users ON DELETE RESTRICT): accounts.owner_user_id,
platforms.owner_user_id, threads.user_id, closed_positions.owner_user_id,
portfolio_value_history.owner_user_id, net_worth_corrections.owner_user_id (only when that table
exists, 014 creates it) and proposals.created_by_user_id. Manual price_cache rows get a nullable
owner_user_id (fetched prices stay NULL, global). Attribution columns stay nullable with FK ON
DELETE SET NULL: audit_log.user_id, transactions.created_by_user_id, transactions.updated_by_user_id,
proposals.decided_by_user_id (only confirmed and rejected proposals are decided). proposals also
gets scope_account_ids integer[] NOT NULL DEFAULT '{}'. No owner or actor column has a database
default; the ORM stamps them.

Name uniqueness moves from global to per owner: every unique constraint and unique single-column
index on accounts.name and platforms.name is found in the catalog and dropped, then UNIQUE
(owner_user_id, name) is added to each. uq_accounts_id_currency (020's composite FK target) stays.
The key is plain (owner_user_id, name); case-insensitive uniqueness is an app-level check in
Phase 49.

Transactions with no account are re-homed per currency to admin-owned liquid accounts named
'Unassigned (upgrade)' (IDR) and 'Unassigned (upgrade) USD' (USD), created only when needed. One
currency per account because the composite FK (account_id, currency) rejects a USD row in an IDR
account. Each re-homed row gets one audit_log row, operation 'rehome_026', before {"account_id": null}
and after holding the new account id and name, with string, int or null values only, and user_id
NULL (the migration is a system writer). Orphans already count in cashflow_transactions but not in
net_worth(), so only the liquid half of net worth changes, by exactly the re-homed sum. The only
row-count changes 026 makes are accounts +created and audit_log +re-homed. Closed positions and
snapshots with no platform get a direct owner and are only counted in the report.

The t.* views (transactions_idr, cashflow_transactions) are dropped and recreated with 020's SQL so
they carry the two new transactions columns; date_helpers is not touched.

Runs in the single transaction alembic/env.py opens, so any raise rolls everything back.
`backend/entrypoint.sh` runs `alembic upgrade head` on every start under `set -e`.

Dry run by default (013's pattern): the real work runs first, so the report reflects the real
post-backfill state, and when it assigned any row but MONAI_OWNERSHIP_026_APPLY is not "1" it
prints the report and raises, rolling all of it back; nothing is committed and the revision is
not stamped. With nothing to assign (a fresh or empty database) it returns normally unarmed, with
all the DDL applied, so a fresh database always boots. An unarmed rebuild of an install with data
crash-loops (`restart: unless-stopped` plus `set -e`): read the report with
`docker compose logs backend`, then `docker compose stop backend`.

Imports nothing from backend.* and reads exactly one environment variable,
MONAI_OWNERSHIP_026_APPLY (the arming exception to 024/025's "reads no env var" rule). Output is
counts and schema object names only, never an account or platform name, merchant, note or amount,
because boot logs get pasted.

Every step is guarded (ADD COLUMN IF NOT EXISTS, WHERE ... IS NULL, constraints created only when
absent), and nullable actor columns are backfilled only in the run that adds them, so a later run
never stamps the admin onto a row written by a system job.

downgrade(): refuses (RuntimeError, nothing changed) when two owners share an account or platform
name, because restoring the global uniques would need rows merged or renamed, which it never does.
Otherwise it drops both views, the per-owner uniques and every added column, restores
ix_accounts_name, platforms_name_key and ix_platforms_name, and recreates both views. No row is
deleted. Re-homed transactions and the Unassigned accounts stay after a downgrade; moving them back
is a hand job from the rehome_026 audit rows.
"""
import json
import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a78c8bde2f26"
down_revision: Union[str, None] = "5b1f8d3a6c92"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LIST_BASE_TABLES = """
    SELECT table_name FROM information_schema.tables
    WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
    ORDER BY table_name
"""

_TRANSACTIONS_IDR = """
CREATE VIEW transactions_idr AS
SELECT t.*,
       CASE WHEN t.currency = 'IDR' THEN t.amount ELSE t.amount * r.rate END AS amount_idr,
       CASE WHEN t.currency = 'IDR' THEN 1 ELSE r.rate END AS fx_rate,
       CASE WHEN t.currency = 'IDR' THEN NULL
            ELSE COALESCE(r.rate_effective_date, r.rate_date) END AS fx_rate_date
FROM transactions t
LEFT JOIN LATERAL (
    SELECT c.rate, c.rate_date, c.rate_effective_date
    FROM fx_rate_cache c
    WHERE t.currency = 'USD'
      AND c.base_currency = 'USD' AND c.quote_currency = 'IDR'
      AND c.rate_date BETWEEN t.date::date - 7 AND t.date::date
    ORDER BY c.rate_date DESC
    LIMIT 1
) r ON true
"""

_NOT_INVESTMENT = (
    "WHERE NOT EXISTS ("
    "SELECT 1 FROM accounts a WHERE a.id = t.account_id AND a.type = 'investment')"
)

# Owner roots: NOT NULL, FK RESTRICT, backfilled WHERE col IS NULL on every run.
_OWNER_ROOTS = (
    ("accounts", "owner_user_id"),
    ("platforms", "owner_user_id"),
    ("threads", "user_id"),
    ("closed_positions", "owner_user_id"),
    ("portfolio_value_history", "owner_user_id"),
    ("net_worth_corrections", "owner_user_id"),
    ("proposals", "created_by_user_id"),
)
# Nullable columns, each with the row filter that picks what the admin gets, only in the
# run that adds the column.
_NULLABLE_BACKFILL = (
    ("price_cache", "owner_user_id", "RESTRICT", "source = 'manual'"),
    ("proposals", "decided_by_user_id", "SET NULL", "status IN ('confirmed', 'rejected')"),
    ("audit_log", "user_id", "SET NULL", "true"),
    ("transactions", "created_by_user_id", "SET NULL", "true"),
    ("transactions", "updated_by_user_id", "SET NULL", None),  # never backfilled
)
# Tables with a plain index on the owner column (accounts and platforms get the unique's).
_OWNER_INDEXES = (
    ("threads", "user_id"),
    ("closed_positions", "owner_user_id"),
    ("portfolio_value_history", "owner_user_id"),
    ("net_worth_corrections", "owner_user_id"),
)
_UNIQUES = (
    ("accounts", "uq_accounts_owner_name"),
    ("platforms", "uq_platforms_owner_name"),
)
_ADDED_COLUMNS = (*_OWNER_ROOTS, *((t, c) for t, c, _a, _f in _NULLABLE_BACKFILL))

_NAME_ATTNUM = "(SELECT attnum FROM pg_attribute WHERE attrelid = CAST(:tbl AS regclass) AND attname = 'name')"
_NAME_ONLY_CONSTRAINTS = f"""
    SELECT c.conname FROM pg_constraint c
    WHERE c.conrelid = CAST(:tbl AS regclass) AND c.contype = 'u'
      AND c.conkey = ARRAY[{_NAME_ATTNUM}]
    ORDER BY c.conname
"""
# indkey is an int2vector, indexed from 0; do not cast it to int2[] and compare.
_NAME_ONLY_INDEXES = f"""
    SELECT ic.relname FROM pg_index i
    JOIN pg_class ic ON ic.oid = i.indexrelid
    WHERE i.indrelid = CAST(:tbl AS regclass) AND i.indisunique AND NOT i.indisprimary
      AND i.indpred IS NULL AND i.indexprs IS NULL AND i.indnatts = 1
      AND i.indkey[0] = {_NAME_ATTNUM}
      AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid)
    ORDER BY ic.relname
"""


def _table_counts(conn) -> dict[str, int]:
    """Per-table row count for every public base table, discovered via information_schema
    rather than hand-listed so an un-remembered table is still covered. Table names come
    from the catalog, never from user input."""
    tables = [r[0] for r in conn.execute(sa.text(_LIST_BASE_TABLES))]
    counts: dict[str, int] = {}
    for t in tables:
        counts[t] = conn.execute(sa.text('SELECT count(*) FROM "' + t + '"')).scalar()
    return counts


def _has_table(conn, table: str) -> bool:
    return conn.execute(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar()


def _has_column(conn, table: str, column: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        ).first()
    )


def _has_constraint(conn, table: str, name: str) -> bool:
    return bool(
        conn.execute(
            sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = CAST(:t AS regclass)"),
            {"n": name, "t": table},
        ).first()
    )


def _swap_name_uniques(conn, table: str, new_name: str) -> dict:
    """Drop every name-only unique on `table` (constraints first, then standalone indexes), add
    UNIQUE (owner_user_id, name), and refuse to finish if a name-only unique index is left."""
    quote = conn.dialect.identifier_preparer.quote
    constraints = [r[0] for r in conn.execute(sa.text(_NAME_ONLY_CONSTRAINTS), {"tbl": table})]
    for name in constraints:
        conn.execute(sa.text(f"ALTER TABLE {table} DROP CONSTRAINT {quote(name)}"))
    indexes = [r[0] for r in conn.execute(sa.text(_NAME_ONLY_INDEXES), {"tbl": table})]
    for name in indexes:
        conn.execute(sa.text(f"DROP INDEX {quote(name)}"))
    added = False
    if not _has_constraint(conn, table, new_name):
        conn.execute(sa.text(f"ALTER TABLE {table} ADD CONSTRAINT {new_name} UNIQUE (owner_user_id, name)"))
        added = True
    left = conn.execute(
        sa.text(
            "SELECT count(*) FROM pg_index i WHERE i.indrelid = CAST(:tbl AS regclass) AND i.indisunique "
            f"AND i.indnatts = 1 AND i.indkey[0] = {_NAME_ATTNUM}"
        ),
        {"tbl": table},
    ).scalar()
    if left:
        raise RuntimeError(
            f"Ownership 026 ABORT: a unique index on {table}.name alone is still present. "
            "Nothing was changed."
        )
    return {"dropped": [*constraints, *indexes], "added": new_name if added else None}


def _rebuild_views(conn) -> None:
    conn.execute(sa.text("DROP VIEW IF EXISTS cashflow_transactions"))
    conn.execute(sa.text("DROP VIEW IF EXISTS transactions_idr"))
    conn.execute(sa.text(_TRANSACTIONS_IDR))
    conn.execute(sa.text(f"CREATE VIEW cashflow_transactions AS SELECT t.* FROM transactions_idr t {_NOT_INVESTMENT}"))


def _rehome_orphans(conn, admin: int) -> tuple[int, int]:
    """Give every transaction with no account an admin-owned liquid account of its own currency.
    Returns (transactions re-homed, accounts created)."""
    rehomed = created = 0
    currencies = [
        r[0]
        for r in conn.execute(
            sa.text("SELECT DISTINCT currency FROM transactions WHERE account_id IS NULL ORDER BY currency")
        )
    ]
    for currency in currencies:
        name = "Unassigned (upgrade)" if currency == "IDR" else f"Unassigned (upgrade) {currency}"
        row = conn.execute(
            sa.text("SELECT id, type, currency FROM accounts WHERE owner_user_id = :a AND name = :n"),
            {"a": admin, "n": name},
        ).first()
        if row is None:
            account = conn.execute(
                sa.text(
                    "INSERT INTO accounts (name, type, currency, owner_user_id) "
                    "VALUES (:n, 'liquid', :c, :a) RETURNING id"
                ),
                {"n": name, "c": currency, "a": admin},
            ).scalar_one()
            created += 1
        elif (row.type, row.currency) != ("liquid", currency):
            raise RuntimeError(
                f"Ownership 026 ABORT: an admin account named '{name}' exists but is not a liquid "
                f"{currency} account. Nothing was changed."
            )
        else:
            account = row.id
        ids = [
            r[0]
            for r in conn.execute(
                sa.text(
                    "UPDATE transactions SET account_id = :acc "
                    "WHERE account_id IS NULL AND currency = :c RETURNING id"
                ),
                {"acc": account, "c": currency},
            )
        ]
        for tid in ids:  # ints and strings only: a Decimal in an audit dict is not JSON serializable
            conn.execute(
                sa.text(
                    "INSERT INTO audit_log (entity, entity_id, operation, before, after) "
                    "VALUES ('transaction', :tid, 'rehome_026', CAST(:b AS jsonb), CAST(:a AS jsonb))"
                ),
                {"tid": tid, "b": json.dumps({"account_id": None}), "a": json.dumps({"account_id": account, "account": name})},
            )
        rehomed += len(ids)
    return rehomed, created


def assign_ownership(conn, *, armed: bool) -> dict:
    """Add the owner and actor columns, assign everything to the admin, swap the name
    uniques and rebuild the views, all inside the caller's transaction."""
    before = _table_counts(conn)
    admin = conn.execute(sa.text("SELECT id FROM users WHERE is_admin ORDER BY id LIMIT 1")).scalar()
    if admin is None:
        raise RuntimeError("Ownership 026 ABORT: there is no admin user. Nothing was changed.")

    # 2. Columns, nullable first. `had[(table, col)]` is whether the column pre-dated this run;
    # a table that is absent (net_worth_corrections may be) has no key.
    had: dict[tuple[str, str], bool] = {}
    for table, col in _ADDED_COLUMNS:
        if not _has_table(conn, table):
            continue
        had[(table, col)] = _has_column(conn, table, col)
        conn.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} integer"))
    conn.execute(
        sa.text("ALTER TABLE proposals ADD COLUMN IF NOT EXISTS scope_account_ids integer[] NOT NULL DEFAULT '{}'")
    )

    # 3. Backfill. Owner roots on every run; nullable actors only in the run that added them.
    assigned: dict[tuple[str, str], int] = {}
    for table, col in _OWNER_ROOTS:
        if (table, col) in had:
            assigned[(table, col)] = conn.execute(
                sa.text(f"UPDATE {table} SET {col} = :a WHERE {col} IS NULL"), {"a": admin}
            ).rowcount
    for table, col, _action, where in _NULLABLE_BACKFILL:
        if where is not None and not had[(table, col)]:
            assigned[(table, col)] = conn.execute(
                sa.text(f"UPDATE {table} SET {col} = :a WHERE {where}"), {"a": admin}
            ).rowcount

    # Counted before the re-home so the report shows what 026 found.
    orphans = {
        cur: n for cur, n in conn.execute(
            sa.text("SELECT currency, count(*) FROM transactions WHERE account_id IS NULL GROUP BY currency ORDER BY currency")
        )
    }
    rehomed, created = _rehome_orphans(conn, admin)

    # 4. Verify before tightening anything.
    for table, col in _OWNER_ROOTS:
        if (table, col) in had:
            nulls = conn.execute(sa.text(f"SELECT count(*) FROM {table} WHERE {col} IS NULL")).scalar()
            if nulls:
                raise RuntimeError(f"Ownership 026 ABORT: {nulls} {table} row(s) still have no owner. Rolling back.")
    manual_unowned = conn.execute(
        sa.text("SELECT count(*) FROM price_cache WHERE source = 'manual' AND owner_user_id IS NULL")
    ).scalar()
    if manual_unowned:
        raise RuntimeError(f"Ownership 026 ABORT: {manual_unowned} manual price row(s) have no owner. Rolling back.")
    after = _table_counts(conn)
    expected = {"accounts": created, "audit_log": rehomed}
    for table in sorted(set(before) | set(after)):
        if before.get(table) is None or after.get(table) is None:
            raise RuntimeError(
                f"Ownership 026 BLAST-RADIUS ABORT: table '{table}' appeared or disappeared "
                f"(before={before.get(table)}, after={after.get(table)}). Rolling back."
            )
        delta = after[table] - before[table]
        if delta != expected.get(table, 0):
            raise RuntimeError(
                f"Ownership 026 BLAST-RADIUS ABORT: table '{table}' changed by {delta} "
                f"(before={before[table]}, after={after[table]}), expected {expected.get(table, 0)}. Rolling back."
            )

    # 5. NOT NULL on the owner roots.
    for table, col in _OWNER_ROOTS:
        if (table, col) in had:
            conn.execute(sa.text(f"ALTER TABLE {table} ALTER COLUMN {col} SET NOT NULL"))

    # 6. Foreign keys to users and owner indexes. The ORM declares none of these (no users model).
    fks = [(t, c, "RESTRICT") for t, c in _OWNER_ROOTS] + [(t, c, a) for t, c, a, _f in _NULLABLE_BACKFILL]
    for table, col, action in fks:
        name = f"fk_{table}_{col}"
        if (table, col) in had and not _has_constraint(conn, table, name):
            conn.execute(
                sa.text(
                    f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({col}) "
                    f"REFERENCES users (id) ON DELETE {action}"
                )
            )
    for table, col in _OWNER_INDEXES:
        if (table, col) in had:
            conn.execute(sa.text(f"CREATE INDEX IF NOT EXISTS ix_{table}_{col} ON {table} ({col})"))

    # 7. Names unique per owner.
    swaps = {table: _swap_name_uniques(conn, table, name) for table, name in _UNIQUES}

    # 8. Views carry the two new transactions columns.
    _rebuild_views(conn)

    report = {
        "assigned": assigned,
        "swaps": swaps,
        "orphans": orphans,
        "rehomed": rehomed,
        "accounts_created": created,
        "closed_without_platform": conn.execute(
            sa.text("SELECT count(*) FROM closed_positions WHERE platform_id IS NULL")
        ).scalar(),
        "snapshots_without_platform": conn.execute(
            sa.text("SELECT count(*) FROM portfolio_value_history WHERE platform_id IS NULL")
        ).scalar(),
    }
    work = sum(assigned.values()) + rehomed + created
    _print_report(report, work, armed)
    if work > 0 and not armed:
        raise RuntimeError(
            "Ownership 026 DRY RUN: printed the report above; nothing is committed. "
            "Set MONAI_OWNERSHIP_026_APPLY=1 to apply. Rolling back."
        )
    return report


def _print_report(report: dict, work: int, armed: bool) -> None:
    """Counts, table names and index or constraint names only: never a row value (boot logs get pasted)."""
    head = "APPLIED:" if armed else "DRY RUN (nothing will be committed):"
    print(f"Ownership 026 {head}")
    for (table, col), n in sorted(report["assigned"].items()):
        print(f"  {table}.{col}: {n} row(s) to the admin")
    by_currency = ", ".join(f"{cur} {n}" for cur, n in report["orphans"].items())
    print(f"  transactions with no account: {sum(report['orphans'].values())}" + (f" ({by_currency})" if by_currency else ""))
    print(f"  re-homed: {report['rehomed']} transaction(s) into {report['accounts_created']} new account(s)")
    print(f"  closed_positions with no platform: {report['closed_without_platform']}")
    print(f"  portfolio_value_history with no platform: {report['snapshots_without_platform']}")
    for table, swap in sorted(report["swaps"].items()):
        added = f"add {swap['added']}" if swap["added"] else "per-owner unique already in place"
        print(f"  uniqueness {table}: drop [{', '.join(swap['dropped'])}]; {added}")
    print(f"  total rows assigned: {work}")


def upgrade() -> None:
    assign_ownership(op.get_bind(), armed=os.environ.get("MONAI_OWNERSHIP_026_APPLY") == "1")


def downgrade() -> None:
    conn = op.get_bind()
    for table in ("accounts", "platforms"):
        if conn.execute(sa.text(f"SELECT 1 FROM {table} GROUP BY name HAVING count(*) > 1 LIMIT 1")).first():
            raise RuntimeError(
                "Ownership 026 downgrade refused: two owners share an account or platform name. "
                "Nothing was changed."
            )
    conn.execute(sa.text("DROP VIEW IF EXISTS cashflow_transactions"))
    conn.execute(sa.text("DROP VIEW IF EXISTS transactions_idr"))
    for table, name in _UNIQUES:
        conn.execute(sa.text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}"))
    # 001 and 004's shapes: a unique index on accounts.name, and a unique constraint plus a unique index on platforms.name.
    conn.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_accounts_name ON accounts (name)"))
    if not _has_constraint(conn, "platforms", "platforms_name_key"):
        conn.execute(sa.text("ALTER TABLE platforms ADD CONSTRAINT platforms_name_key UNIQUE (name)"))
    conn.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_platforms_name ON platforms (name)"))
    for table, col in (*_ADDED_COLUMNS, ("proposals", "scope_account_ids")):
        conn.execute(sa.text(f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS {col}"))
    conn.execute(sa.text(_TRANSACTIONS_IDR))
    conn.execute(sa.text(f"CREATE VIEW cashflow_transactions AS SELECT t.* FROM transactions_idr t {_NOT_INVESTMENT}"))
