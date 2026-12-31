"""
In-process daily scheduler (D-13/D-14, Phase 39 D-07).

The stack's first always-on background component: an `AsyncIOScheduler` started
in the FastAPI lifespan (backend/main.py). Four daily jobs: the FX warm job
(00:30, before the snapshot) caches yesterday's USD->IDR rate in one range
call (Phase 42 D-23); the snapshot job refreshes all prices then writes one
`portfolio_value_history` row per holding (history cannot be backfilled, D-13,
so collection must start now); the attachment purge clears raw upload bytes
older than 7 days. A fourth job (06:00, plus one run at boot) turns each due SBN coupon and
maturity into a pending Inbox proposal; it never writes the ledger itself (quick 261117-rw1).

APScheduler hardening (T-05-06-DOS, 05-RESEARCH.md Pattern 3 + Pitfall 3):
`misfire_grace_time=3600` + `coalesce=True` avoid a thundering catch-up after
downtime; `max_instances=1` never overlaps two runs; `replace_existing=True`
keeps startup idempotent. Timezone is Asia/Jakarta.
"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)


def daily_portfolio_snapshot_job() -> None:
    """Sync job — APScheduler runs non-coroutine jobs in its own thread pool, so
    this safely reuses the existing sync `get_session_sync()` path without
    blocking the asyncio event loop.

    Refreshes all prices once, system-wide (force=True — the snapshot wants today's
    freshest values), then writes each active user's per-holding history rows in
    that user's own session and commit (D-21). A scheduler thread inherits no
    ContextVars, so each user is set explicitly. One user's failure is logged and
    the loop goes on; per-ticker errors are already absorbed inside the callees.
    """
    from backend import scope, users
    from backend.db import get_session_sync
    from backend.portfolio import snapshot_all_holdings
    from backend.prices import refresh_all_prices

    with scope.as_user(users.admin_user_id()), get_session_sync() as db:
        refresh_all_prices(db, force=True)
        db.commit()
    for uid in users.active_user_ids():
        try:
            with scope.as_user(uid), get_session_sync() as db:
                snapshot_all_holdings(db)
                db.commit()
        except Exception:
            logger.exception("daily snapshot failed for user %s; the other users go on", uid)


def refresh_today_snapshot_job(user_id: int) -> None:
    """After a trade or an approved proposal: rewrite `user_id`'s snapshot rows for today
    from current holdings and cached prices, so a new or changed position counts today
    instead of after the next 01:00 run. Queued by a route with the acting user's id
    (D-09); other users' rows are untouched. No price fetch (a ticker with no cached
    price yet stays out until the next refresh). One transaction: a failure keeps
    the old rows. Never raises.
    """
    from datetime import date

    from sqlalchemy import delete

    from backend import scope
    from backend.db import get_session_sync
    from backend.models import PortfolioValueHistory
    from backend.portfolio import snapshot_all_holdings

    try:
        with scope.as_user(user_id), get_session_sync() as db:
            # same date.today() as snapshot_all_holdings
            db.execute(delete(PortfolioValueHistory).where(
                PortfolioValueHistory.snapshot_date == date.today(),
                PortfolioValueHistory.owner_user_id == user_id,
            ))
            snapshot_all_holdings(db)
            db.commit()
    except Exception:
        logger.exception("today's snapshot refresh failed; the earlier rows stay")


def daily_fx_warm_job() -> None:
    """Sync job: cache the last week of USD->IDR rates (one range call, D-23).

    Never raises — a vendor outage is a log line, not a crashed job.
    """
    from backend import scope, users
    from backend.db import get_session_sync
    from backend.fx import warm_recent_rates

    try:
        with scope.as_user(users.admin_user_id()), get_session_sync() as db:
            n = warm_recent_rates(db)
        logger.info("fx warm: %d rate(s) stored", n)
    except Exception:
        logger.exception("fx warm failed")


def daily_attachment_purge_job() -> None:
    """Sync job: NULL the raw bytes of attachments past the retention window."""
    from backend import scope, users
    from backend.attachments import purge_expired
    from backend.db import get_session_sync

    with scope.as_user(users.admin_user_id()), get_session_sync() as db:
        n = purge_expired(db)
    logger.info("attachment purge: %d raw file(s) cleared", n)


def daily_bond_proposals_job() -> None:
    """Sync job: propose each active user's due SBN coupons and maturities (pending only, nothing applied).

    Per user, in its own session and commit (D-21). Never raises: one user's error or a race on
    the unique schedule key rolls back that user only, and the next run retries.
    """
    from backend import fx, scope, users
    from backend.bonds import propose_due
    from backend.db import get_session_sync

    for uid in users.active_user_ids():
        try:
            with scope.as_user(uid), get_session_sync() as db:
                n = propose_due(db, fx._jakarta_today())
                db.commit()
            logger.info("bond proposals: %d created for user %s", n, uid)
        except Exception:
            logger.exception("bond proposals failed for user %s", uid)


def build_scheduler() -> AsyncIOScheduler:
    """Build the AsyncIOScheduler with the daily FX warm, snapshot, purge and bond-proposal jobs registered.

    Returns an un-started scheduler; the caller (the FastAPI lifespan) owns
    start()/shutdown(). 01:00 Asia/Jakarta is a low-traffic window (D-14 leaves
    the time to Claude's discretion).
    """
    scheduler = AsyncIOScheduler(timezone="Asia/Jakarta")
    scheduler.add_job(
        daily_fx_warm_job,
        trigger=CronTrigger(hour=0, minute=30, timezone="Asia/Jakarta"),
        id="daily_fx_warm",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        daily_portfolio_snapshot_job,
        trigger=CronTrigger(hour=1, minute=0, timezone="Asia/Jakarta"),
        id="daily_portfolio_snapshot",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
        # One run at boot: the app is often off at 01:00, and a skipped day is
        # never backfilled. Rows already written today are skipped, not doubled.
        next_run_time=datetime.now(ZoneInfo("Asia/Jakarta")),
    )
    scheduler.add_job(
        daily_attachment_purge_job,
        trigger=CronTrigger(hour=3, minute=0, timezone="Asia/Jakarta"),
        id="daily_attachment_purge",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
    )
    # next_run_time=now adds one run at boot, so a day the server was down at 06:00 still proposes.
    scheduler.add_job(
        daily_bond_proposals_job,
        trigger=CronTrigger(hour=6, minute=0, timezone="Asia/Jakarta"),
        id="daily_bond_proposals",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
        max_instances=1,
        next_run_time=datetime.now(ZoneInfo("Asia/Jakarta")),
    )
    return scheduler
