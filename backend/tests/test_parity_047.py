"""The hand-run parity snapshot for migration 026 is read-only and refuses an implicit database.

Runs the owner's real command as a subprocess against monai_test only (conftest guards
DATABASE_URL). All values are synthetic; the test reads row counts, never contents.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]
TABLES = ("accounts", "transactions", "price_cache", "fx_rate_cache", "portfolio_value_history", "audit_log")


def _counts() -> dict[str, int]:
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.connect() as c:
            return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in TABLES}
    finally:
        engine.dispose()


def _run(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "backend.parity_047"],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300,
    )


def test_parity_runs_read_only_on_test_db():
    before = _counts()
    r = _run(dict(os.environ))
    assert r.returncode == 0, r.stderr
    assert "database=monai_test" in r.stderr
    assert "transaction_read_only=on" in r.stderr
    out = json.loads(r.stdout)
    for key in ("net_worth", "cashflow", "trend", "investments", "no_account", "unassigned_upgrade"):
        assert key in out
    assert "liquid_total" in out["net_worth"] and "investment_total" in out["net_worth"]
    assert _counts() == before


def test_parity_refuses_without_database_url():
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    r = _run(env)
    assert r.returncode != 0
    assert "Refusing" in r.stderr
    assert r.stdout == ""
