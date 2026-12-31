"""Hand-run, read-only parity snapshot for migration 026 (Phase 47).

    DATABASE_URL=... python -m backend.parity_047 > ~/p047-before.json

Run it before and after 026 and diff the two files: the admin's numbers must not move,
except the no-account and 'Unassigned (upgrade)' sections (and the liquid half of net
worth by exactly the re-homed sum). It refuses without an explicit DATABASE_URL
(backend/config.py would default to the LIVE database), forces a read-only connection,
and prints the target database on stderr.

The output carries real values: write it outside the repo and never commit it.
It imports only names that exist before Phase 48 (principal_for and scope.CURRENT_USER_ID
are Phase 46), so the same file runs from a pre-048 worktree for the "before" capture.
It calls the pure read functions, never an HTTP route.
"""
import json
import os
import sys


def main() -> int:
    if not os.environ.get("DATABASE_URL"):
        print("Refusing: set DATABASE_URL explicitly; backend/config.py would default to the live database.",
              file=sys.stderr)
        return 2
    # Must be set before backend.db builds its engine, hence the imports below sit in main.
    os.environ["PGOPTIONS"] = (os.environ.get("PGOPTIONS", "") + " -c default_transaction_read_only=on").strip()

    from sqlalchemy import text

    from backend import net_worth_history, portfolio, scope, tools, users
    from backend.db import SessionLocal, engine

    with engine.connect() as c:
        name = c.execute(text("SELECT current_database()")).scalar_one()
        ro = c.execute(text("SHOW transaction_read_only")).scalar_one()
    if ro != "on":
        print("Refusing: the connection is not read-only.", file=sys.stderr)
        return 3
    print(f"database={name} transaction_read_only={ro}", file=sys.stderr)

    # Reads are scoped to the acting user (Phase 48): the snapshot is the admin's numbers.
    admin = users.principal_for(None)
    if admin is None:
        print("Refusing: no active admin.", file=sys.stderr)
        return 4
    scope.CURRENT_USER_ID.set(admin.user_id)

    db = SessionLocal()

    def nw():
        r = tools.net_worth(db)
        keys = ("liquid_total", "investment_total", "total_realized_pnl", "accounts_covered", "accounts_total")
        return {k: r[k] for k in keys}

    def cashflow():
        out = {}
        for period in ("all_time", "last_month"):
            s, e = tools.resolve_period(period)
            out[period] = {
                "totals": tools._flow_totals(s, e),
                "by_category": tools._spending_by_category(s, e, 10)["rows"],
                "accounts": tools.account_balances(s, e)["rows"],
            }
        out["monthly_trend"] = tools._monthly_trend(6)["rows"]
        return out

    def no_account():
        rows = db.execute(text(
            "SELECT currency, count(*) AS n, COALESCE(sum(amount), 0) AS total FROM transactions "
            "WHERE account_id IS NULL GROUP BY currency ORDER BY currency")).mappings().all()
        return [dict(r) for r in rows]

    def unassigned_upgrade():
        rows = db.execute(text(
            "SELECT a.name, a.currency, count(t.id) AS n, COALESCE(sum(t.amount), 0) AS total "
            "FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id "
            "WHERE a.name LIKE 'Unassigned (upgrade)%' GROUP BY a.id, a.name, a.currency "
            "ORDER BY a.name")).mappings().all()
        return [dict(r) for r in rows]

    sections = {
        "net_worth": nw,
        "cashflow": cashflow,
        "trend": lambda: net_worth_history.monthly_net_worth_series(months=72, db=db),
        "investments": lambda: {"summary": portfolio.portfolio_summary(db),
                                "value_history": portfolio.value_history_series(db, "All")},
        "no_account": no_account,
        "unassigned_upgrade": unassigned_upgrade,
    }
    result = {}
    for key, fn in sections.items():
        try:
            result[key] = fn()
        except Exception as exc:  # one broken section must not stop the snapshot
            db.rollback()
            result[key] = {"error": type(exc).__name__}
    db.close()
    print(json.dumps(result, sort_keys=True, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
