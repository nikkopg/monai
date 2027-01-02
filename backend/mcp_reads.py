"""MCP-only read tools: trades, the full ledger and the caller's own proposals.

Registered by mcp_server only, never in tools.TOOLS: every extra tool costs the small
local chat model accuracy. They call the app's own route functions, so scoping, masking
and filters have one implementation.
"""
import uuid

from sqlalchemy import desc

from backend import scope
from backend.db import get_session_sync
from backend.mcp_writes import _parse_day, _refuse, _safe
from backend.models import Platform, Proposal
from backend.proposals import expire_stale

MAX_LIMIT = 200


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, MAX_LIMIT)), max(0, offset)


def _check_days(*days: str | None) -> None:
    if any(d is not None and _parse_day(d) is None for d in days):
        _refuse("Dates must be YYYY-MM-DD.")


@_safe
def list_trades(platform: str | None = None, ticker: str | None = None, start_date: str | None = None,
                end_date: str | None = None, limit: int = 50, offset: int = 0) -> dict:
    from backend.main import list_closed_positions, list_portfolio_events

    _check_days(start_date, end_date)
    limit, offset = _page(limit, offset)

    def wanted(row_ticker, day) -> bool:
        return ((ticker is None or row_ticker.casefold() == ticker.strip().casefold())
                and (start_date or "") <= day.isoformat() <= (end_date or "9999"))

    with get_session_sync() as db:
        names = dict(db.query(Platform.id, Platform.name).filter(Platform.id.in_(scope.owned_platform_ids())).all())
        if platform is not None:
            names = {i: n for i, n in names.items() if n.casefold() == platform.strip().casefold()}
            if not names:
                _refuse("Unknown platform, call find_platforms.")
        # ponytail: loads each platform's whole ledger and pages in Python; page in SQL past ~10k trades.
        events = [(names[i], e) for i in names for e in list_portfolio_events(i, db) if wanted(e.ticker, e.date)]
        events.sort(key=lambda x: (x[1].date, x[1].id), reverse=True)
        closed = [c for c in list_closed_positions(db)
                  if (platform is None or c.platform_id in names) and wanted(c.ticker, c.close_date)]
    return {
        "tool": "list_trades",
        "total": len(events),
        "rows": [{"id": e.id, "platform": name, "cash_amount": _str(e.cash_amount), "quantity": _str(e.filled_quantity),
                  "price": _str(e.price), "fee": _str(e.fee),
                  **e.model_dump(mode="json", include={"date", "ticker", "event_type", "currency", "fee_kind"})}
                 for name, e in events[offset:offset + limit]],
        "closed_positions": [{"ticker": c.ticker, "platform": c.platform_name, "close_date": c.close_date.isoformat(),
                              "realized_pnl_idr": _str(c.realized_pnl)} for c in closed],
        "note": "Trades of a fully sold position are deleted and only its closed_positions entry remains, so a trade "
                "missing here may still have been recorded. A buy can also be an opening lot: a holding entered by hand.",
    }


def _str(d) -> str | None:
    return None if d is None else format(d.normalize(), "f") if d else "0"


@_safe
def search_ledger(text: str | None = None, account: str | None = None, category: str | None = None,
                  kind: str | None = None, amount_min: float | None = None, amount_max: float | None = None,
                  start_date: str | None = None, end_date: str | None = None, limit: int = 50,
                  offset: int = 0) -> dict:
    from backend.main import list_transactions
    from backend.models import Account

    _check_days(start_date, end_date)
    if kind not in (None, "expense", "income", "transfer"):
        _refuse("kind must be expense, income or transfer.")
    limit, offset = _page(limit, offset)
    with get_session_sync() as db:
        names = dict(db.query(Account.id, Account.name).filter(Account.id.in_(scope.visible_account_ids())).all())
        account_id = None
        if account is not None:
            hits = [i for i, n in names.items() if n.casefold() == account.strip().casefold()]
            if len(hits) != 1:
                _refuse("No single account has that name, call find_accounts.")
            account_id = hits[0]
        rows = list_transactions(q=text, account_id=account_id, category=category, type=kind, amount_min=amount_min,
                                 amount_max=amount_max, date_from=start_date, date_to=end_date,
                                 limit=limit + 1, offset=offset, db=db)
    return {
        "tool": "search_ledger",
        "rows": [{"amount": _str(r.amount), "account": names.get(r.account_id), **r.model_dump(mode="json", include={
            "id", "date", "currency", "category", "merchant", "notes", "is_transfer", "trade_kind"})}
            for r in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


@_safe
def list_proposals(proposal_id: str | None = None, status: str | None = None, limit: int = 20) -> dict:
    with get_session_sync() as db:
        expire_stale(db)
        q = db.query(Proposal).filter(Proposal.channel == "mcp",
                                      Proposal.created_by_user_id == scope.current_user_id())
        if proposal_id is not None:
            try:
                q = q.filter(Proposal.id == uuid.UUID(proposal_id))
            except ValueError:
                _refuse("No proposal with that id.")
        if status is not None:
            q = q.filter(Proposal.status == status)
        out = []
        for p in q.order_by(desc(Proposal.created_at)).limit(_page(limit, 0)[0]):
            rows = p.payload.get("rows") or []
            out.append({  # never the code or the token
                "proposal_id": str(p.id), "operation": p.operation, "status": p.status, "row_count": len(rows),
                "skipped": sum(1 for r in rows if r.get("skip")), "first_row": rows[0].get("after") if rows else None,
                "created_at": p.created_at.isoformat(), "expires_at": p.expires_at.isoformat(),
                "status_changed_at": p.status_changed_at.isoformat(),
                "locked": p.status == "pending" and p.failed_attempts >= 5,
            })
    if proposal_id is not None and not out:
        _refuse("No proposal with that id.")
    return {"tool": "list_proposals", "rows": out}


MCP_READS = {"list_trades": list_trades, "search_ledger": search_ledger, "list_proposals": list_proposals}
