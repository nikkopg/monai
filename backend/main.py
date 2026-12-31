"""
monai backend — FastAPI.

Run (dev):
    cd monai
    uv run --with-requirements backend/requirements.txt uvicorn backend.main:app --reload

Endpoints:
    GET  /health                 the only open route (no ledger data); every other route requires the API key (Phase 40.1)
    GET  /cashflow/summary       aggregate dashboard payload (D-08) (requires API key)
    GET  /cashflow/networth-history  composed monthly net-worth series, compute-on-read (NWH-02) (requires API key)
    GET  /accounts               (requires API key)
    POST /accounts               create an account (requires API key)
    PUT  /accounts/{id}          edit an account (requires API key)
    DELETE /accounts/{id}        delete (reassign-then-delete via ?reassign_to=) (requires API key)
    GET  /transactions?limit=50  (requires API key)
    POST /transactions          create one (logs new spending)
    PUT  /transactions/{id}     partial-update a transaction (requires API key)
    DELETE /transactions/{id}   delete a transaction (requires API key)
    GET  /categories            category tree, tx_count + effective color, ?kind= filter (requires API key)
    POST /categories            create a category (requires API key)
    PUT  /categories/{id}       edit a category (requires API key)
    DELETE /categories/{id}     delete (reassign-then-delete via ?reassign_to=) (requires API key)
    GET  /categories/{name}/affected-count  tx count for a category + its descendants (requires API key)
    POST /categories/rename     rename a category (single-row, D-11) (requires API key)
    POST /categories/merge      merge one category into another (requires API key)
    PUT  /portfolio-events/{id}  edit a buy/sell/dividend event + its cash leg (requires API key)
    DELETE /portfolio-events/{id}  delete an event + its cash leg (requires API key)
    GET  /closed-positions      realized P&L records of positions sold to zero, newest close first (requires API key)
    PUT  /closed-positions/{id}  correct a record's realized P&L or close date, audited (requires API key)
    DELETE /closed-positions/{id}  delete a record; its P&L leaves the total, cash is untouched (requires API key)
    POST /import                multipart CSV upload (Wallet export)
    POST /threads/{id}/attachments  upload one CSV, PDF or image to a chat, parsed once in code; creates the thread if new (requires API key)
    GET  /attachments/locality  {local, destination}: where an attached file would be sent (requires API key)
    GET  /mcp-servers           list external MCP servers, secrets masked (requires API key)
    POST /mcp-servers           add a server, created disabled; a local command needs acknowledged_local_read (requires API key)
    PUT  /mcp-servers/{id}      edit a server; slug and transport are fixed (requires API key)
    DELETE /mcp-servers/{id}    delete a server (requires API key)
    POST /mcp-servers/{id}/test connect, list the tools and their review status; stores only changed_count (requires API key)
    PUT  /mcp-servers/{id}/enabled  enable bound to the reviewed tools_hash, 409 if it changed; disable needs none (requires API key)
    PUT  /mcp-servers/{id}/tools/{tool}  set one tool's policy: ask, always or deny (requires API key)
    POST /threads/{id}/ext-calls/{call_id}  allow or deny a waiting external call; 409 if answered, expired or its turn ended (requires API key)
    PUT  /threads/{id}/mcp-servers  set the thread's external servers, applies from the next turn (requires API key)
    POST /query-stream          streaming SSE agent response; one run per thread, optional thread_id, 409 if busy (requires API key)
    POST /query-stream/{run_id}/cancel  stop a run and reject its pending chat proposals (requires API key)
    GET  /threads               list chat threads, newest first (requires API key)
    GET  /threads/{id}          thread with messages and live proposal status (requires API key)
    PATCH /threads/{id}         rename a thread (requires API key)
    DELETE /threads/{id}        delete a thread, 409 while its run is active (requires API key)
    POST /threads/{id}/compact  summarise the older turns now, 409 while a run or compaction is active (requires API key)
    POST /threads/{id}/clear    hide every turn from the prompt and drop the summary, 409 while a run or compaction is active (requires API key)
    GET  /threads/{id}/stream   re-attach to the active or last-finished run (requires API key)
    GET  /proposals             list pending proposals, lazy expiry first (requires API key)
    GET  /proposals/counts      {"pending": N} after lazy expiry (requires API key)
    POST /proposals/{id}/confirm  apply a pending chat proposal by token (requires API key)
    POST /proposals/{id}/approve  apply any pending proposal, any channel (requires MONAI_APPROVER_KEY)
    POST /proposals/{id}/reject   reject a pending proposal (API key: chat only; MONAI_APPROVER_KEY: any channel)
    GET  /settings              effective settings, keys masked (requires API key)
    PUT  /settings              partial-update settings (requires API key)
"""

import asyncio
import copy
import hmac
import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastmcp.utilities.lifespan import combine_lifespans
from sqlalchemy import desc, func, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend import auth, ext_calls, scope, users
from backend.attachments import MAX_UPLOAD_BYTES
from backend.attachments_api import router as attachments_router
from backend.admin_api import router as admin_router
from backend.auth_api import router as auth_router
from backend.skills_api import router as skills_router
from backend.mcp_client_api import router as mcp_client_router
from backend.auth import (
    current_user,
    optional_approver,
    require_admin,
    require_api_key,
    require_approver_key,
    require_reject_scope,
    require_session,
)
from backend.mcp_server import build_mcp
from backend.db import get_session, get_session_sync
from backend.importer import import_csv_text
from backend.mcp_writes import _load_refs, duplicate_flags
from backend.scheduler import refresh_today_snapshot_job
from backend.models import (
    Account, AuditLog, Category, ClosedPosition, Holding, Platform, PortfolioEvent, Proposal, Transaction,
)
from backend.net_worth_history import monthly_net_worth_series
from backend.portfolio import filled_quantity
from backend.portfolio import portfolio_summary as compose_portfolio_summary
from backend.proposals import ALL_SKIPPED_MSG, expire_stale, transition
from backend.portfolio import value_history_series
from backend.writes import (
    COUPON_CATEGORY,
    apply_add_account,
    apply_add_balance_adjustment,
    apply_add_category,
    apply_add_coupon,
    apply_add_funded_buy,
    apply_add_funded_sell,
    apply_add_member,
    apply_delete_closed_position,
    apply_edit_closed_position,
    _closed_snapshot,
    apply_add_holding,
    apply_add_platform,
    apply_add_portfolio_event,
    apply_add_transaction,
    apply_add_transfer,
    apply_delete_account,
    apply_delete_category,
    apply_delete_holding,
    apply_delete_platform,
    apply_delete_portfolio_event,
    apply_delete_transaction,
    apply_delete_transaction_or_pair,
    apply_edit_account,
    apply_edit_category,
    apply_edit_holding,
    apply_edit_platform,
    apply_edit_portfolio_event,
    apply_edit_transaction,
    apply_merge_category,
    apply_remove_member,
    apply_rename_category,
    apply_set_price,
    _portfolio_event_snapshot,
    _refuse_locked_leg,
    _require_deletable_account,
    SHARE_OWNER_ONLY,
)
from backend.schemas import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    AffectedCountResponse,
    BalanceAdjustmentCreate,
    BulkActionResponse,
    BulkDeleteRequest,
    BulkRecategorizeRequest,
    CashflowSummary,
    CategoryCreate,
    CategoryMergeRequest,
    CategoryNode,
    CategoryRenameRequest,
    CategoryUpdate,
    ClosedPositionOut,
    ClosedPositionUpdate,
    ConfirmRequest,
    DirectoryUserOut,
    RowSkipRequest,
    FundedBuyCreate,
    FundedSellCreate,
    ImportResponse,
    HoldingCreate,
    HoldingOut,
    HoldingUpdate,
    MemberAdd,
    MembersOut,
    NetWorth,
    NetWorthHistoryResponse,
    PlatformCreate,
    PlatformOut,
    PlatformUpdate,
    PortfolioEventCreate,
    PortfolioEventOut,
    PortfolioEventUpdate,
    PortfolioSummary,
    PriceOverrideRequest,
    ProposalApproverOut,
    ProposalOut,
    QueryRequest,
    SettingsOut,
    SettingsUpdate,
    ThreadDetailOut,
    ThreadOut,
    ThreadTitleUpdate,
    TransactionCreate,
    TransactionOut,
    TransactionUpdate,
    TransferCreate,
    SharePreviewOut,
    ValueHistoryResponse,
)
from backend.tools import (
    account_balances,
    net_worth,
    resolve_period,
    _descendant_ids,
    _find_category_node,
    _flow_totals,
    coupon_of_other,
    merchant_mask,
    _monthly_trend,
    _spending_by_category,
)
from backend.settings import (
    get_effective_settings,
    mask_key,
    upsert_settings,
)

logging.basicConfig(level=logging.INFO)
# httpx logs every request's full URL at INFO, and an external MCP URL may carry a
# secret in its query (41 WR-01, D-04).
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


def _check_timezone(session_factory) -> None:
    """Log the effective Python process offset and DB session TimeZone once
    at startup (DEPLOY-04 / D-08). WARNING on mismatch, never raises — a soft
    check must never block boot (a briefly-unreachable DB included).
    """
    offset = datetime.now().astimezone().utcoffset()
    if offset == timedelta(hours=7):
        logger.info("Process timezone offset: +07:00 (Asia/Jakarta)")
    else:
        logger.warning(
            "Process timezone offset is %s, expected +07:00 (Asia/Jakarta) — check the TZ env var",
            offset,
        )
    try:
        with session_factory() as db:
            tz = db.execute(text("SELECT current_setting('TimeZone')")).scalar()
        if tz == "Asia/Jakarta":
            logger.info("DB session TimeZone: Asia/Jakarta")
        else:
            logger.warning(
                "DB session TimeZone is %r, expected 'Asia/Jakarta' — check the PGTZ env var", tz
            )
    except Exception as exc:  # DB briefly unreachable at startup — never block boot
        logger.warning("Could not check DB session TimeZone at startup: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the in-process daily portfolio-value snapshot scheduler (D-13/D-14).

    Also logs the effective process/DB timezone once at startup (D-08).

    entrypoint.sh runs a single uvicorn process (no --workers), so exactly one
    scheduler owns the daily job — no leader election needed.
    NOTE: a future multi-worker deploy would run N schedulers; that would need
    leader election (or an external scheduler) to avoid N duplicate snapshots.
    """
    _check_timezone(get_session_sync)
    try:  # no external call survives a restart (PC-14); never blocks boot
        ext_calls.sweep_at_boot()
    except Exception as exc:
        logger.warning("ext_calls boot sweep failed: %s", type(exc).__name__)

    from backend.scheduler import build_scheduler

    scheduler = build_scheduler()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


# MCP server (Phase 6; curated writes Phase 32) — API-key-gated, its write tools
# only create proposals that need the owner's code. Co-mounted at /mcp on this
# same FastAPI process/port (MCP-01). path="/" here + app.mount("/mcp", ...)
# below == endpoint is exactly /mcp, never /mcp/mcp (RESEARCH Pitfall 3).
mcp = build_mcp()
mcp_app = mcp.http_app(path="/")

# combine_lifespans, never mcp_app.lifespan alone — monai's existing
# scheduler lifespan must keep running (RESEARCH Pitfall 1).
app = FastAPI(
    title="monai", version="0.1.0",
    lifespan=combine_lifespans(lifespan, mcp_app.lifespan),
)

# Local-only dev frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000", "http://127.0.0.1:3000",
        "http://localhost:3001", "http://127.0.0.1:3001",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def mcp_api_key_guard(request: Request, call_next):
    """Outer-app auth guard for the whole /mcp subtree (MCP-04, D-04).

    Registered on the outer FastAPI app (not inside the mounted mcp_app) so
    it runs BEFORE the MCP session manager sees the request (RESEARCH
    Pitfall 4). Reuses the single auth.key_ok() constant-time check — no
    new secret, no hand-rolled comparison. Accepts either the existing
    MONAI_API_KEY header or `Authorization: Bearer <key>` (same secret) for
    client-agnostic MCP clients (RESEARCH A2). Never logs the header value.
    MCP is pinned to the admin, so X-Monai-Session or X-Monai-User on /mcp is a
    confused or forged client and is refused with 401 (Phase 46). MCP is pinned to the admin,
    so the guard puts the admin in context for every MCP tool (Phase 47 D-15b).
    """
    # exactly /mcp and /mcp/...: /mcp-servers is a session route, not the MCP endpoint
    path = request.url.path
    if path == "/mcp" or path.startswith("/mcp/"):
        if not auth._CONFIGURED_KEY:
            return JSONResponse(
                {"detail": "Server misconfigured: MONAI_API_KEY env var is not set"},
                status_code=503,
            )
        key = request.headers.get("MONAI_API_KEY")
        if key is None:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.lower().startswith("bearer "):
                key = auth_header[7:]
        if not auth.key_ok(key):
            return JSONResponse({"detail": "Invalid or missing API key"}, status_code=401)
        if "x-monai-session" in request.headers or "x-monai-user" in request.headers:
            return JSONResponse({"detail": "MCP does not accept a user session or user id"}, status_code=401)
        admin = await run_in_threadpool(users.principal_for, None)
        if admin is None:
            return JSONResponse({"detail": "No active admin"}, status_code=503)
        scope.CURRENT_USER_ID.set(admin.user_id)
    return await call_next(request)


_UPLOAD_PATH = re.compile(r"^/threads/[0-9a-fA-F-]{36}/attachments$")


@app.middleware("http")
async def upload_size_guard(request: Request, call_next):
    """Refuse an oversize upload before FastAPI parses (and spools) the form (Phase 39 D-06a).

    The handler re-checks `UploadFile.size` exactly; this only bounds the body
    (file + 64 KiB of multipart envelope) so a huge request never reaches it.
    """
    if request.method == "POST" and _UPLOAD_PATH.match(request.url.path):
        length = request.headers.get("content-length")
        if length is None or not length.isdigit():
            return JSONResponse({"detail": "Content-Length required"}, status_code=411)
        if int(length) > MAX_UPLOAD_BYTES + 64 * 1024:
            return JSONResponse({"detail": "File is larger than 10 MB"}, status_code=413)
    return await call_next(request)


app.mount("/mcp", mcp_app)
app.include_router(attachments_router)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(skills_router)
app.include_router(mcp_client_router)


@app.exception_handler(scope.NotFound)
def _not_found(request: Request, exc: scope.NotFound):
    """A row that is missing or not visible answers one 404 shape (D-03)."""
    return JSONResponse({"detail": str(exc)}, status_code=404)


class DecidedConflict(Exception):
    """A person already confirmed or rejected this proposal; `body` names them (D-08)."""

    def __init__(self, body: dict):
        super().__init__(body["detail"])
        self.body = body


@app.exception_handler(DecidedConflict)
def _decided_conflict_response(request: Request, exc: DecidedConflict):
    return JSONResponse(exc.body, status_code=409)  # detail stays a string; status and decided_by ride beside it


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/accounts", response_model=list[AccountOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_accounts(db: Session = Depends(get_session)):
    accounts = (
        db.query(Account)
        .filter(Account.id.in_(scope.visible_account_ids()))
        .order_by(Account.name)
        .all()
    )
    ids = [a.id for a in accounts]
    # Per-account lookups for the returned ids, not totals, so a join cannot double anything.
    owners = dict(db.execute(
        text("SELECT a.id, u.username FROM accounts a JOIN users u ON u.id = a.owner_user_id WHERE a.id = ANY(:ids)"),
        {"ids": ids}).all())
    members: dict[int, list[str]] = {i: [] for i in ids}
    inactive: dict[int, list[str]] = {i: [] for i in ids}
    for acc_id, name, active in db.execute(
        text("SELECT m.account_id, u.username, u.is_active FROM account_members m JOIN users u ON u.id = m.user_id "
             "WHERE m.account_id = ANY(:ids)"), {"ids": ids}):
        members[acc_id].append(name)
        if not active:
            inactive[acc_id].append(name)
    me = scope.current_user_id()
    return [
        AccountOut(id=a.id, name=a.name, type=a.type, currency=a.currency, is_owner=a.owner_user_id == me,
                   owner_username=owners.get(a.id), member_usernames=sorted(members[a.id]),
                   inactive_member_usernames=sorted(inactive[a.id]))
        for a in accounts
    ]


@app.post("/accounts", response_model=AccountOut, status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_account(payload: AccountCreate, db: Session = Depends(get_session)):
    """Create an account (CASH-05). Routed through apply_add_account (audited).

    A non-zero opening_balance adds an Adjustment dated today (ONB-01), so it never counts as
    income. Both rows land in one commit: a refusal leaves neither.
    """
    try:
        acc = apply_add_account(db, payload.model_dump(mode="json", exclude={"opening_balance"}))
        if payload.opening_balance:
            apply_add_balance_adjustment(db, acc.id, payload.opening_balance)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    db.refresh(acc)
    from backend.query import reset_engine
    reset_engine()
    return acc


@app.put("/accounts/{account_id}", response_model=AccountOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_account(account_id: int, payload: AccountUpdate, db: Session = Depends(get_session)):
    """Partial-update an account (CASH-05). Only supplied fields change."""
    acc = scope.require_account(db, account_id)
    before = {"id": acc.id, "name": acc.name, "type": acc.type, "currency": acc.currency}
    try:
        apply_edit_account(db, account_id, payload.model_dump(mode="json", exclude_none=True), before)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(acc)
    from backend.query import reset_engine
    reset_engine()
    return acc


def _members_out(db: Session, acc: Account) -> MembersOut:
    """The account's owner and members by id and username, members sorted by username (D-08)."""
    rows = db.execute(
        text("SELECT u.id, u.username, u.is_active FROM users u WHERE u.id = :o "
             "UNION ALL SELECT u.id, u.username, u.is_active FROM account_members m JOIN users u ON u.id = m.user_id "
             "WHERE m.account_id = :a"),
        {"o": acc.owner_user_id, "a": acc.id},
    ).all()
    owner = next(r for r in rows if r.id == acc.owner_user_id)  # by id: no ORDER BY, so no row order
    members = sorted((r for r in rows if r.id != owner.id), key=lambda r: r.username)
    return MembersOut(owner={"id": owner.id, "username": owner.username, "is_active": owner.is_active},
                      members=[{"id": r.id, "username": r.username, "is_active": r.is_active} for r in members])


@app.post("/accounts/{account_id}/members", response_model=MembersOut, status_code=201,
          dependencies=[Depends(require_api_key), Depends(current_user)])
def add_account_member(account_id: int, payload: MemberAdd, db: Session = Depends(get_session)):
    """Owner shares a bank or cash account with one active user (SHARE-01, D-08)."""
    try:
        apply_add_member(db, account_id, payload.user_id)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError:  # a concurrent share got past the checks first, or migration 027's guard refused
        db.rollback()
        raise HTTPException(status_code=422, detail="That person already has access, or this account can't be shared")
    from backend.query import reset_engine
    reset_engine()
    return _members_out(db, scope.require_account(db, account_id))


@app.delete("/accounts/{account_id}/members/{user_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def remove_account_member(account_id: int, user_id: int, db: Session = Depends(get_session)):
    """The owner removes a member, or a member leaves (SHARE-03, SHARE-04, D-08).
    A member who left can no longer read the list, so that answer is a bare status."""
    acc = scope.require_account(db, account_id)
    by_owner = acc.owner_user_id == scope.current_user_id()
    try:
        apply_remove_member(db, account_id, user_id)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    from backend.query import reset_engine
    reset_engine()
    return _members_out(db, acc) if by_owner else {"status": "left"}


@app.get("/accounts/{account_id}/members", response_model=MembersOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def list_account_members(account_id: int, db: Session = Depends(get_session)):
    return _members_out(db, scope.require_account(db, account_id))


@app.get("/accounts/{account_id}/members/preview", response_model=SharePreviewOut,
         dependencies=[Depends(require_api_key), Depends(current_user)])
def preview_member_change(account_id: int, user_id: int, action: Literal["add", "remove"],
                          db: Session = Depends(get_session)):
    """What sharing or unsharing does to the chosen person's net worth (SHARE-07, D-14). Owner only.
    Reads the account's own rows and nothing of the chosen person's accounts."""
    from backend import fx

    try:
        acc = scope.require_owned_account(db, account_id, SHARE_OWNER_ONLY)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    is_active = db.execute(text("SELECT is_active FROM users WHERE id = :u"), {"u": user_id}).scalar()
    if is_active is None or (action == "add" and not is_active):
        raise HTTPException(status_code=422, detail="That person can't be found")
    balance, count = db.execute(
        text("SELECT COALESCE(SUM(amount), 0), COUNT(*) FROM transactions WHERE account_id = :a"), {"a": account_id}
    ).one()
    balance_idr = None
    if acc.currency == fx.BASE or balance == 0:
        balance_idr = balance if acc.currency == fx.BASE else Decimal(0)
    else:
        try:  # the same conversion account_balances uses; no rate means no figure, never the native number
            balance_idr = fx.at_rate(balance, fx.spot_stale_ok(acc.currency, db)[0])
        except fx.FxUnavailable:
            pass
    change = None if balance_idr is None else (balance_idr if action == "add" else -balance_idr) or Decimal(0)
    return SharePreviewOut(account_id=account_id, currency=acc.currency, balance=balance, balance_idr=balance_idr,
                           record_count=count, net_worth_change_idr=change)


@app.get("/users/directory", response_model=list[DirectoryUserOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def users_directory(db: Session = Depends(get_session)):
    """Ids and usernames of the other active people, for the share picker (D-10). Nothing else."""
    rows = db.execute(text("SELECT id, username FROM users WHERE is_active AND id <> :uid ORDER BY username"),
                      scope.uid_params()).all()
    return [{"id": r.id, "username": r.username} for r in rows]


@app.post("/accounts/{account_id}/adjust-balance", status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def adjust_account_balance(account_id: int, payload: BalanceAdjustmentCreate, db: Session = Depends(get_session)):
    """Reconcile an account's derived balance to a target (ACCT-02, CHAT-09).

    Routes through apply_add_balance_adjustment — the delta is computed there
    via a fresh unfiltered SUM(amount), never re-derived here.
    """
    try:
        tx = apply_add_balance_adjustment(db, account_id, payload.target_balance)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(tx)
    from backend.query import reset_engine
    reset_engine()
    return {"transaction_id": tx.id, "amount": str(tx.amount)}


@app.delete("/accounts/{account_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_account(
    account_id: int,
    reassign_to: int | None = None,
    db: Session = Depends(get_session),
):
    """Delete an account with reassign-then-delete (CASH-05, D-05/D-06).

    - No transactions → plain audited delete.
    - Has transactions and no reassign_to → 422 with affected_count (D-06); the
      exact detail shape the UI copy consumes.
    - reassign_to set → the transactions are reassigned to the target account and
      the source is deleted in ONE audited helper call (apply_delete_account
      writes the single AuditLog row capturing the reassignment target + count);
      the reassignment is NOT an inline bulk update here (WARNING 1 fix).

    The reassignment DECISION lives here; the reassignment WRITE lives in the
    audited helper (Open Question 2 — propose_delete_account stays block-only).
    """
    try:
        acc = _require_deletable_account(db, account_id)  # before the record count: the owner sees "stop sharing" first
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    before = {"id": acc.id, "name": acc.name, "type": acc.type, "currency": acc.currency}

    tx_count = int(
        db.execute(
            text("SELECT COUNT(*) FROM transactions WHERE account_id = :aid"),
            {"aid": account_id},
        ).scalar()
        or 0
    )

    if tx_count > 0:
        if reassign_to is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": f"{tx_count} transactions use this account — reassign or delete them first",
                    "affected_count": tx_count,
                },
            )

    try:
        reassigned = apply_delete_account(
            db, account_id, before, reassign_to=reassign_to if tx_count > 0 else None
        )
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))

    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"status": "deleted", "reassigned": reassigned}


# ---------------------------------------------------------------------------
# Platforms (D-12) — managed investment-platform entity, mirrors /accounts.
# Every route requires the API key except /health (Phase 40.1; keyed reads).
# ---------------------------------------------------------------------------


@app.get("/platforms", response_model=list[PlatformOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_platforms(db: Session = Depends(get_session)):
    return db.query(Platform).filter(Platform.id.in_(scope.owned_platform_ids())).order_by(Platform.name).all()


@app.post("/platforms", response_model=PlatformOut, status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_platform(payload: PlatformCreate, db: Session = Depends(get_session)):
    """Create an investment platform (INV-01). Routed through apply_add_platform (audited)."""
    try:
        plat = apply_add_platform(db, payload.model_dump(mode="json"))
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError:  # the unique (owner, name) key is the only one this write can hit
        db.rollback()
        raise HTTPException(status_code=422, detail=f"A platform named '{payload.name}' already exists")
    db.refresh(plat)
    from backend.query import reset_engine
    reset_engine()
    return plat


@app.put("/platforms/{platform_id}", response_model=PlatformOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_platform(platform_id: int, payload: PlatformUpdate, db: Session = Depends(get_session)):
    """Partial-update a platform (INV-01). Only supplied fields change."""
    plat = scope.require_platform(db, platform_id)
    before = {"id": plat.id, "name": plat.name, "kind": plat.kind, "currency": plat.currency}
    try:
        apply_edit_platform(db, platform_id, payload.model_dump(mode="json", exclude_none=True), before)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError:  # the unique (owner, name) key is the only one this write can hit
        db.rollback()
        raise HTTPException(status_code=422, detail=f"A platform named '{payload.name}' already exists")
    db.refresh(plat)
    from backend.query import reset_engine
    reset_engine()
    return plat


@app.delete("/platforms/{platform_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_platform(
    platform_id: int,
    reassign_to: int | None = None,
    db: Session = Depends(get_session),
):
    """Delete a platform with reassign-then-delete (INV-01, D-12).

    - No holdings → plain audited delete.
    - Has holdings and no reassign_to → 422 with affected_count; the exact
      detail shape the PlatformManager copy consumes (`detail.affected_count`).
    - reassign_to set → holdings are reassigned to the target platform and the
      source is deleted in ONE audited helper call (apply_delete_platform writes
      the single AuditLog row capturing the reassignment target + count).
    """
    plat = scope.require_platform(db, platform_id)
    before = {"id": plat.id, "name": plat.name, "kind": plat.kind}

    holdings_count = int(
        db.execute(
            text("SELECT COUNT(*) FROM holdings WHERE platform_id = :pid"),
            {"pid": platform_id},
        ).scalar()
        or 0
    )

    if holdings_count > 0:
        if reassign_to is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": f"{holdings_count} holdings use this platform — reassign or delete them first",
                    "affected_count": holdings_count,
                },
            )
        scope.require_platform(db, reassign_to)
        reassigned = apply_delete_platform(db, platform_id, before, reassign_to=reassign_to)
    else:
        reassigned = apply_delete_platform(db, platform_id, before)

    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"status": "deleted", "reassigned": reassigned}


# Seconds a request waits for price sources. The button gets longer: it is a request to wait.
PRICE_PAGE_BUDGET = 5
PRICE_BUTTON_BUDGET = 15


@app.get("/platforms/{platform_id}/detail", dependencies=[Depends(require_api_key), Depends(current_user)])
def platform_detail(platform_id: int, db: Session = Depends(get_session)):
    """Scoped PnL detail for one platform (PLAT-01/D-05) — keyed read.

    Reuses portfolio.portfolio_summary(db)'s existing per-platform group dict
    (subtotal + holdings with realized_pnl/unrealized_pnl/current_value) — no
    new response_model, matching PortfolioSummary.groups[i]'s own Decimal-
    passthrough convention. Lazy price refresh mirrors investments_summary's
    idiom (the caller's own tickers, capped at PRICE_PAGE_BUDGET). Not registered in backend/tools.py TOOLS (D-05 — kept off the
    agent/MCP surface).
    """
    try:
        platform = scope.require_platform(db, platform_id)
    except scope.NotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    from backend.prices import refresh_all_prices

    # only stale tickers (D-09), same idiom as investments_summary
    refresh_all_prices(db, force=False, platform_ids=scope.owned_platform_ids(), budget=PRICE_PAGE_BUDGET)
    db.commit()
    summary = compose_portfolio_summary(db, usd_view=True)
    group = next((g for g in summary["groups"] if g["platform_id"] == platform_id), None)
    # Closed positions leave the holdings list but keep their P&L in this platform's Realized stat.
    closed_realized = db.query(func.coalesce(func.sum(ClosedPosition.realized_pnl), 0)).filter(
        ClosedPosition.platform_id == platform_id).scalar()
    return {**group, "closed_realized_pnl": closed_realized} if group else {
        "platform_id": platform_id, "platform_name": platform.name,
        "kind": platform.kind, "subtotal": 0, "holdings": [], "closed_realized_pnl": closed_realized,
    }


# ---------------------------------------------------------------------------
# Investments (INV-01/06/07) — event ledger + direct holding override + summary.
# Every write route requires the API key (T-05-03-AC); GET /investments/summary
# is a keyed read composing holdings + price_cache + portfolio.py calculators.
# ---------------------------------------------------------------------------


@app.post("/portfolio-events", response_model=PortfolioEventOut, status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_portfolio_event(payload: PortfolioEventCreate, db: Session = Depends(get_session)):
    """Log a dividend (INV-07, D-01). Buys and sells need a liquid account: they go through
    POST /portfolio-events/funded-buy and /funded-sell, so this route returns 422 for them.

    event_type is validated to the {buy,sell,dividend} literal set at the schema
    boundary (422 on anything else). The helper inserts the event, audits it, then
    recomputes the holding's qty/avg_cost from the full ledger.
    """
    if payload.event_type != "dividend":
        raise HTTPException(
            status_code=422,
            detail="Buys and sells name an Investment liquid account: use POST /portfolio-events/funded-buy "
                   "or /portfolio-events/funded-sell. This route logs dividends only.",
        )
    try:
        ev = apply_add_portfolio_event(db, payload.model_dump(mode="json"))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(ev)
    from backend.query import reset_engine
    reset_engine()
    return ev


@app.get("/portfolio-events", response_model=list[PortfolioEventOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_portfolio_events(platform_id: int, db: Session = Depends(get_session)):
    """One platform's buy/sell/dividend event ledger, date-desc (PLAT-01/D-05)
    — keyed read. Reuses PortfolioEventOut directly, no new DTO. Not
    registered in backend/tools.py TOOLS (D-05 — kept off the agent/MCP surface).
    """
    rows = (
        db.query(PortfolioEvent, Transaction.amount)
        .outerjoin(Transaction, Transaction.id == PortfolioEvent.transaction_id)
        .filter(PortfolioEvent.platform_id == platform_id,
                PortfolioEvent.platform_id.in_(scope.owned_platform_ids()))
        .order_by(desc(PortfolioEvent.date))
        .all()
    )
    out = []
    for ev, amount in rows:
        item = PortfolioEventOut.model_validate(ev)
        item.cash_amount = abs(amount) if amount is not None else None
        item.filled_quantity = filled_quantity(ev)
        out.append(item)
    return out


@app.put("/portfolio-events/{event_id}", response_model=PortfolioEventOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_portfolio_event(event_id: int, payload: PortfolioEventUpdate, background: BackgroundTasks, db: Session = Depends(get_session)):
    """Partial-update a buy/sell/dividend event; its linked cash leg and the holding follow."""
    ev = scope.require_portfolio_event(db, event_id)
    before = _portfolio_event_snapshot(ev)
    after = payload.model_dump(mode="json", exclude_none=True)  # MoneyDecimal -> float, safe for AuditLog JSON
    try:
        apply_edit_portfolio_event(db, event_id, after, before)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    out = PortfolioEventOut.model_validate(ev)  # before the commit: a sell edit may have closed, and deleted, the event
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return out


@app.delete("/portfolio-events/{event_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_portfolio_event(event_id: int, background: BackgroundTasks, db: Session = Depends(get_session)):
    """Delete a buy/sell/dividend/deposit event (and its linked cash leg); non-deposit deletes recompute the holding."""
    ev = scope.require_portfolio_event(db, event_id)
    before = _portfolio_event_snapshot(ev)
    try:
        deleted_tx_id = apply_delete_portfolio_event(db, event_id, before)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return {"status": "deleted", "id": event_id, "deleted_transaction_id": deleted_tx_id}


@app.post("/portfolio-events/funded-buy", status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_funded_buy(payload: FundedBuyCreate, background: BackgroundTasks, db: Session = Depends(get_session)):
    """Direct (non-agent) funded 'buy' — cash leg + portfolio event (CHAT-09/XFER-03).

    Coerces quantity/price/cash_amount to float before calling apply_add_funded_buy
    (see LOAD-BEARING comment below) — apply_add_transaction/apply_add_portfolio_event
    write their `after` dict straight into AuditLog.after (JSONB), so a raw Decimal
    would break serialization even on this non-proposal REST path.
    """
    # LOAD-BEARING: coerce to float, not Decimal — apply_add_funded_buy builds an
    # inner after-dict that flows straight into AuditLog.after (JSONB); a raw
    # Decimal there raises TypeError on write (auditlog-decimal-json-gotcha).
    # float is JSON-serializable and still supports the primitive's own abs()/
    # negation, matching 14-02's propose_add_funded_buy convention exactly.
    after = {
        "source_account_name": payload.source_account_name, "platform_id": payload.platform_id,
        "ticker": payload.ticker, "quantity": float(payload.quantity), "price": float(payload.price),
        "cash_amount": float(payload.cash_amount), "cash_currency": payload.cash_currency,
        "event_currency": payload.event_currency, "date": payload.date,
        "notes": payload.notes, "asset_type": payload.asset_type,
        "fee": float(payload.fee) if payload.fee else None, "fee_kind": payload.fee_kind,
        # mode="json" turns Decimal and date into strings, which AuditLog can serialize
        "bond": payload.bond.model_dump(mode="json") if payload.bond else None,
    }
    try:
        result = apply_add_funded_buy(db, after)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(result["transaction"])
    db.refresh(result["portfolio_event"])
    from backend.query import reset_engine
    reset_engine()
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return {"transaction_id": result["transaction"].id, "portfolio_event_id": result["portfolio_event"].id}


@app.post("/portfolio-events/funded-sell", status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_funded_sell(payload: FundedSellCreate, background: BackgroundTasks, db: Session = Depends(get_session)):
    """Direct (non-agent) funded 'sell' — cash leg + portfolio event (CHAT-09/XFER-03)."""
    # LOAD-BEARING: float, not Decimal — see create_funded_buy's comment above.
    after = {
        "source_account_name": payload.source_account_name, "platform_id": payload.platform_id,
        "ticker": payload.ticker, "quantity": float(payload.quantity), "price": float(payload.price),
        "cash_amount": float(payload.cash_amount), "cash_currency": payload.cash_currency,
        "event_currency": payload.event_currency, "date": payload.date,
        "notes": payload.notes, "asset_type": payload.asset_type,
        "fee": float(payload.fee) if payload.fee else None, "fee_kind": payload.fee_kind,
    }
    try:
        result = apply_add_funded_sell(db, after)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(result["transaction"])
    closed = result["closed_position"]
    if closed is None:  # a close deleted the event; there is nothing to refresh
        db.refresh(result["portfolio_event"])
    from backend.query import reset_engine
    reset_engine()
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return {
        "transaction_id": result["transaction"].id,
        "portfolio_event_id": None if closed is not None else result["portfolio_event"].id,
        "closed_position_id": closed.id if closed is not None else None,
    }


@app.get("/closed-positions", response_model=list[ClosedPositionOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_closed_positions(db: Session = Depends(get_session)):
    """Realized P&L records of positions sold to zero, newest close first (quick 261107-nq6).

    Keyed read for the Investments page. Not registered in backend/tools.py TOOLS:
    chat sees only the total, through net_worth.
    """
    rows = (
        db.query(ClosedPosition, Platform.name)
        .outerjoin(Platform, Platform.id == ClosedPosition.platform_id)
        .filter(ClosedPosition.owner_user_id == scope.current_user_id())
        .order_by(desc(ClosedPosition.close_date), desc(ClosedPosition.id))
        .all()
    )
    return [
        ClosedPositionOut(
            id=c.id, ticker=c.ticker, platform_id=c.platform_id, platform_name=name,
            realized_pnl=c.realized_pnl, close_date=c.close_date,
        )
        for c, name in rows
    ]


def _closed_out(db: Session, rec: ClosedPosition) -> ClosedPositionOut:
    plat = db.get(Platform, rec.platform_id) if rec.platform_id is not None else None
    return ClosedPositionOut(
        id=rec.id, ticker=rec.ticker, platform_id=rec.platform_id,
        platform_name=plat.name if plat is not None else None,
        realized_pnl=rec.realized_pnl, close_date=rec.close_date,
    )


@app.put("/closed-positions/{closed_id}", response_model=ClosedPositionOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_closed_position(closed_id: int, payload: ClosedPositionUpdate, db: Session = Depends(get_session)):
    """Correct a closed record's realized P&L or close date. Audited."""
    rec = scope.require_closed_position(db, closed_id)
    before = _closed_snapshot(rec)
    try:
        apply_edit_closed_position(db, closed_id, payload.model_dump(mode="json", exclude_none=True), before)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    out = _closed_out(db, rec)
    db.commit()
    return out


@app.delete("/closed-positions/{closed_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_closed_position(closed_id: int, db: Session = Depends(get_session)):
    """Delete a closed record; its realized P&L leaves the total. No cash transaction is touched. Audited."""
    rec = scope.require_closed_position(db, closed_id)
    try:
        apply_delete_closed_position(db, closed_id, _closed_snapshot(rec))
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    return {"status": "deleted", "id": closed_id}


@app.post("/holdings", response_model=HoldingOut, status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_holding(payload: HoldingCreate, db: Session = Depends(get_session)):
    """Direct holding override — seed a position without an event history (D-03).

    Position identity is (ticker, platform_id) (Quick 260711-rb2): the same
    ticker on two different platforms is two valid rows; a duplicate
    (ticker, platform_id) violates the composite unique constraint.
    """
    try:
        holding = apply_add_holding(db, payload.model_dump(mode="json"))
        db.commit()
    except ValueError as e:
        db.rollback()  # the holding row was already flushed
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail=f"'{payload.ticker}' already exists on that platform",
        )
    db.refresh(holding)
    from backend.query import reset_engine
    reset_engine()
    return holding


@app.put("/holdings/{holding_id}", response_model=HoldingOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_holding(holding_id: int, payload: HoldingUpdate, db: Session = Depends(get_session)):
    """Direct holding override — partial-update a holding (D-03). Audited."""
    holding = scope.require_holding(db, holding_id)
    before = {
        "id": holding.id, "ticker": holding.ticker,
        "quantity": str(holding.quantity), "avg_cost": str(holding.avg_cost),
        "asset_type": holding.asset_type, "platform_id": holding.platform_id,
        "bond": None if holding.coupon_rate is None else {
            "rate": str(holding.coupon_rate), "floating": holding.coupon_floating,
            "pay_day": holding.coupon_day,
            "maturity_date": holding.maturity_date.isoformat() if holding.maturity_date else None,
            "tax_pct": str(holding.coupon_tax_pct), "coupon_account_id": holding.coupon_account_id,
        },
    }
    try:
        apply_edit_holding(db, holding_id, payload.model_dump(mode="json", exclude_none=True), before)
        db.commit()
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError:
        # IN-01: renaming ticker onto an existing (ticker, platform_id) violates
        # the composite unique constraint — 422, not an unhandled 500.
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail=f"'{payload.ticker or holding.ticker}' already exists on that platform",
        )
    db.refresh(holding)
    from backend.query import reset_engine
    reset_engine()
    return holding


@app.delete("/holdings/{holding_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_holding(holding_id: int, db: Session = Depends(get_session)):
    """Direct holding override — delete a holding (D-03). Audited."""
    holding = scope.require_holding(db, holding_id)
    before = {
        "id": holding.id, "ticker": holding.ticker,
        "quantity": str(holding.quantity), "avg_cost": str(holding.avg_cost),
    }
    try:
        apply_delete_holding(db, holding_id, before)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    from backend.query import reset_engine
    reset_engine()
    return {"status": "deleted"}


@app.get("/investments/summary", response_model=PortfolioSummary, dependencies=[Depends(require_api_key), Depends(current_user)])
def investments_summary(db: Session = Depends(get_session)):
    """Composed portfolio payload (D-05, INV-06) — keyed read.

    Reads every holding, joins the latest price_cache price per ticker, and
    hands them to portfolio.py's pure calculators: platform-grouped holdings
    with per-holding unrealized/realized P&L, totals, and an 'as of' timestamp.
    A ticker with no price_cache row → null current price + null unrealized for
    that holding. Lazy refresh (D-09): the caller's stale tickers are refreshed
    server-side on load (force=False, waiting at most PRICE_PAGE_BUDGET), so the summary reflects reasonably fresh prices without a
    manual button click. Per-ticker failures are swallowed inside refresh_all_prices.
    """
    from backend.prices import refresh_all_prices

    # only stale tickers (D-09)
    refresh_all_prices(db, force=False, platform_ids=scope.owned_platform_ids(), budget=PRICE_PAGE_BUDGET)
    db.commit()
    return compose_portfolio_summary(db, usd_view=True)


@app.get("/investments/history", response_model=ValueHistoryResponse, dependencies=[Depends(require_api_key), Depends(current_user)])
def investments_history(range: str = "All", db: Session = Depends(get_session)):
    """Daily portfolio value + P&L series (VZ-02, INVX-01) — keyed read.

    Reads the already-populated portfolio_value_history (D-13/D-14); makes NO
    fx.get_rate call. range accepts 1M/3M/6M/All; an unrecognized token maps
    to 422 (V4/V5). No-backfill (D-13): a fresh collector returns an empty
    series, not an error.
    """
    try:
        points = value_history_series(db, range)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"points": points}


@app.post("/prices/refresh", dependencies=[Depends(require_api_key), Depends(current_user)])
def refresh_prices(db: Session = Depends(get_session)):
    """Force-fetch the caller's tickers' live prices (INV-02/03, D-09).

    Calls refresh_all_prices(force=True), waiting at most PRICE_BUTTON_BUDGET; per-ticker failures are swallowed
    inside (adapters return None, never raise — Pitfall 2) so one failing/slow
    source never 500s the endpoint. Returns {refreshed, skipped, failed} counts.
    """
    from backend.prices import refresh_all_prices
    from backend.query import reset_engine

    counts = refresh_all_prices(db, force=True, platform_ids=scope.owned_platform_ids(), budget=PRICE_BUTTON_BUDGET)
    db.commit()
    reset_engine()
    return counts


@app.post("/prices/override", dependencies=[Depends(require_api_key), Depends(current_user)])
def override_price(payload: PriceOverrideRequest, db: Session = Depends(get_session)):
    """Manually set a ticker's price (INV-04, D-11). Positive-price validated at
    the schema boundary (422); writes price_cache source='manual', audited."""
    try:
        apply_set_price(db, payload.ticker, payload.price)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"status": "ok", "ticker": payload.ticker}


# Categories tagged on is_transfer=True rows that are NOT real liquid<->liquid
# transfer-pair legs — writes.py's apply_add_balance_adjustment (category=
# 'Adjustment') and apply_add_funded_buy/_sell (category='Investment'). These
# rows have transfer_pair_id=None, same as an untagged is_transfer row, so the
# category is the only signal that distinguishes "known bookkeeping tag,
# surface it under expense/income by sign" from "unclassified is_transfer
# row, keep it out of both expense/income buckets until it's better understood"
# (17-UI-SPEC Component 2 locked semantics + RESEARCH Pitfall 5).
_NON_PAIR_TRANSFER_CATEGORIES = ("Adjustment", "Investment")
_TRADE_KINDS = {"buy": "buy", "sell": "sell", "dividend": "coupon"}


@app.get("/transactions", response_model=list[TransactionOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_transactions(
    q: str | None = None,
    account_id: int | None = None,
    category: str | None = None,
    type: str | None = None,
    amount_min: float | None = None,
    amount_max: float | None = None,
    include_transfers: bool = True,
    cashflow: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_session),
):
    """Filtered, paged transaction ledger (D-01/D-02, REC-01/02/05) — keyed read.

    Every param is one parameterized `.filter()` — never string-built SQL
    (T-17-04). `category` resolves a parent/group name to its node + all
    descendants via tools.py's hierarchy helpers (Pitfall 3), falling back to
    an exact-string match when no node resolves. `type=transfer` keys off
    `transfer_pair_id IS NOT NULL`, NOT `is_transfer` (17-UI-SPEC Component 2,
    critical item #4) — a real transfer-pair leg. `type=expense`/`income` gate
    on sign + `transfer_pair_id IS NULL`, additionally excluding an
    unclassified is_transfer row that isn't one of the known Adjustment/
    Investment bookkeeping categories (see _NON_PAIR_TRANSFER_CATEGORIES).
    Still queries the base `transactions` table, NOT `cashflow_transactions`
    (a full ledger must include investment-account rows). `cashflow=true` is
    the "cash-flow view": the rows the chat chip tools aggregate (is_transfer
    false, investment-account rows excluded, NULL-account rows kept), added so
    a source chip opens exactly the rows behind a quoted number (Phase 37
    D-14a); the default false keeps the full-ledger semantics. Hard-capped at 500
    rows regardless of the requested `limit` (Pitfall 4) — the Records page
    pages via `offset`. Open read (no require_api_key), matching the
    unmodified endpoint's existing convention.
    Each row also carries `amount_idr`, `fx_rate` and `fx_rate_date` from the
    transactions_idr view (null when no rate within 7 days; D-16).
    """
    query = db.query(Transaction).filter(Transaction.account_id.in_(scope.visible_account_ids()))
    if q:
        # The masked label, so a ticker can't be probed; notes of another owner's coupon leg stay out (D-24).
        query = query.filter(text(
            "(" + merchant_mask("transactions") + " ILIKE :q OR (NOT " + coupon_of_other("transactions")
            + " AND transactions.notes ILIKE :q))"
        ).bindparams(**scope.uid_params({"q": f"%{q}%"})))
    if account_id is not None:
        query = query.filter(Transaction.account_id == account_id)
    if category is not None:
        node = _find_category_node(category)
        if node is not None:
            query = query.filter(Transaction.category_id.in_(_descendant_ids(node)))
        else:
            query = query.filter(Transaction.category == category)  # fallback exact match
    if type == "expense":
        query = query.filter(
            Transaction.amount < 0,
            Transaction.transfer_pair_id.is_(None),
            or_(Transaction.is_transfer.is_(False), Transaction.category.in_(_NON_PAIR_TRANSFER_CATEGORIES)),
        )
    elif type == "income":
        query = query.filter(
            Transaction.amount > 0,
            Transaction.transfer_pair_id.is_(None),
            or_(Transaction.is_transfer.is_(False), Transaction.category.in_(_NON_PAIR_TRANSFER_CATEGORIES)),
        )
    elif type == "transfer":
        query = query.filter(Transaction.transfer_pair_id.isnot(None))  # LOCKED: pair-id, not is_transfer (Pitfall 5)
    elif not include_transfers:
        query = query.filter(Transaction.is_transfer == False)
    if cashflow:
        # NOT EXISTS (via .has) keeps NULL-account rows, like the
        # cashflow_transactions view does (T-12-02).
        query = query.filter(
            Transaction.is_transfer.is_(False),
            ~Transaction.account.has(Account.type == "investment"),
        )
    if amount_min is not None:
        query = query.filter(func.abs(Transaction.amount) >= amount_min)
    if amount_max is not None:
        query = query.filter(func.abs(Transaction.amount) <= amount_max)
    try:
        start = datetime.fromisoformat(date_from) if date_from else None
        end = datetime.fromisoformat(date_to) + timedelta(days=1) if date_to else None
    except ValueError:
        raise HTTPException(status_code=422, detail="date_from/date_to must be valid ISO dates")
    if start is not None:
        query = query.filter(Transaction.date >= start)
    if end is not None:
        # date_to is an inclusive calendar day from the caller's POV — widen
        # to an exclusive upper bound so a same-day timestamp isn't dropped
        # (mirrors resolve_period's [start, end) convention).
        query = query.filter(Transaction.date < end)
    rows = (
        query.order_by(desc(Transaction.date))
        .offset(offset)
        .limit(min(limit, 500))
        .all()
    )
    # D-16: enrich the page with amount_idr / fx_rate / fx_rate_date.
    from backend import fx

    usd_days = [r.date.date() for r in rows if r.currency != fx.BASE]
    if usd_days:
        try:
            fx.ensure_flow_rates(db, min(usd_days), max(usd_days))
        except fx.FxUnavailable:
            pass  # the view then yields NULL and the row shows "no rate yet", never a guessed rate
    idr = {
        m["id"]: m
        for m in db.execute(
            text("SELECT id, amount_idr, fx_rate, fx_rate_date FROM transactions_idr WHERE id = ANY(:ids)"),
            {"ids": [r.id for r in rows]},
        ).mappings()
    } if rows else {}
    authors = {
        u["id"]: u["username"]
        for u in db.execute(
            text("SELECT id, username FROM users WHERE id = ANY(:ids)"),
            {"ids": list({r.created_by_user_id for r in rows if r.created_by_user_id is not None})},
        ).mappings()
    }
    # D-11: the proposer, one join per page; a missing proposal row leaves the record unattributed.
    proposers = {
        p["id"]: p["username"]
        for p in db.execute(
            text("SELECT t.id, u.username FROM transactions t "
                 "JOIN proposals pr ON pr.id = t.proposal_id "
                 "JOIN users u ON u.id = pr.created_by_user_id WHERE t.id = ANY(:ids)"),
            {"ids": [r.id for r in rows]},
        ).mappings()
    }
    # D-21/D-22: a trade's cash leg is labelled for everyone and locked for a viewer who doesn't
    # own the platform; only the event type and the platform's owner are read, never the ticker.
    me = scope.current_user_id()
    trades = {
        t["transaction_id"]: (_TRADE_KINDS[t["event_type"]], t["owner_user_id"] != me)
        for t in db.execute(
            text("SELECT pe.transaction_id, pe.event_type, p.owner_user_id FROM portfolio_events pe "
                 "JOIN platforms p ON p.id = pe.platform_id "
                 "WHERE pe.transaction_id = ANY(:ids) AND pe.event_type IN ('buy', 'sell', 'dividend')"),
            {"ids": [r.id for r in rows]},
        ).mappings()
    }
    # D-19: a boolean only, never the sibling leg's account.
    pair_ids = {r.transfer_pair_id for r in rows if r.transfer_pair_id is not None}
    visible = set(db.execute(scope.visible_account_ids()).scalars()) if pair_ids else set()
    hidden_pairs = {
        leg["transfer_pair_id"]
        for leg in db.execute(
            text("SELECT transfer_pair_id, account_id FROM transactions WHERE transfer_pair_id = ANY(:pids)"),
            {"pids": list(pair_ids)},
        ).mappings()
        if leg["account_id"] not in visible
    } if pair_ids else set()
    out = []
    for r in rows:
        kind, locked = trades.get(r.id, (None, False))
        extra = {
            **{k: idr[r.id][k] if r.id in idr else None for k in ("amount_idr", "fx_rate", "fx_rate_date")},
            "created_by": authors.get(r.created_by_user_id),
            "proposed_by": proposers.get(r.id),
            "trade_kind": kind,
            "trade_locked": locked,
            "counter_leg_hidden": r.transfer_pair_id in hidden_pairs,
        }
        if kind == "coupon" and locked:
            extra["merchant"] = COUPON_CATEGORY  # a legacy "Coupon <ticker>" merchant names the ticker
        out.append(TransactionOut.model_validate(r).model_copy(update=extra))
    return out


def _category_rollup(db: Session, rows: list, children: dict) -> list[dict]:
    """Join id/color/icon onto spending_by_category's name-keyed rows+children
    (11-04) to build the CategoryRollup shape (CAT-04). Root names are unique
    (top_name is always a root, per _ROLLUP_FROM's COALESCE), so descendants
    are collected per-root to avoid cross-root name collisions; color falls
    back to the nearest ancestor's when NULL (D-14), same rule as GET /categories.
    """
    cats = db.execute(
        text("SELECT id, name, parent_id, color, icon FROM categories")
    ).fetchall()
    by_id = {r[0]: {"id": r[0], "name": r[1], "parent_id": r[2], "color": r[3], "icon": r[4]} for r in cats}
    children_of: dict[int | None, list[dict]] = {}
    for node in by_id.values():
        children_of.setdefault(node["parent_id"], []).append(node)
    roots_by_name = {n["name"]: n for n in by_id.values() if n["parent_id"] is None}

    def _effective_color(node: dict) -> str | None:
        if node["color"] is not None or node["parent_id"] is None:
            return node["color"]
        return _effective_color(by_id[node["parent_id"]])

    def _descendants(node_id: int, acc: dict[str, dict]) -> None:
        for child in children_of.get(node_id, []):
            acc[child["name"]] = child
            _descendants(child["id"], acc)

    result = []
    for top_name, total in rows:
        root = roots_by_name.get(top_name)
        if root is None:
            continue
        descendants: dict[str, dict] = {}
        _descendants(root["id"], descendants)
        kids = []
        for sub_name, sub_total in children.get(top_name, []):
            node = descendants.get(sub_name)
            if node is None:
                continue
            kids.append({
                "id": node["id"], "name": node["name"],
                "color": _effective_color(node), "icon": node["icon"], "total": sub_total,
            })
        result.append({
            "id": root["id"], "name": root["name"], "color": root["color"],
            "icon": root["icon"], "total": total, "children": kids,
        })
    return result


@app.get("/cashflow/summary", response_model=CashflowSummary, dependencies=[Depends(require_api_key), Depends(current_user)])
def cashflow_summary(
    period: str = "this_month",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_session),
):
    """Single aggregate dashboard payload (D-08, CASH-01/02/03).

    Resolves the period exactly once and composes existing tools.py
    aggregations + account_balances/monthly_trend (Plan 02). trend always
    covers >=6 months regardless of the selected period (Pitfall 4). This is
    a keyed read (require_api_key, Phase 40.1).
    """
    try:
        s, e = resolve_period(period, start_date, end_date)
    except ValueError as exc:
        # Same mapping as the sibling write endpoints (update_account, etc.):
        # an unrecognized/malformed period is a client error, never a raw 500.
        # Named `exc` (not `e`) so it can't shadow the end-bound `e` above.
        raise HTTPException(status_code=422, detail=str(exc))
    # Dashboard policy (D-06): show the IDR part, report what could not be converted.
    t = _flow_totals(s, e)
    totals = {"income": float(t["income"]), "expense": float(t["expense"]), "net": float(t["net"])}
    by_cat_result = _spending_by_category(s, e, 10)
    by_category = _category_rollup(db, by_cat_result["rows"], by_cat_result["children"])
    accounts = account_balances(s, e)["rows"]
    trend = _monthly_trend(6)["rows"]
    return CashflowSummary(
        totals=totals, by_category=by_category, accounts=accounts, trend=trend,
        unconverted_count=t["unconverted_count"], unconverted_usd=float(t["unconverted_usd"]),
        currency="IDR")


@app.get("/fx/rate", dependencies=[Depends(require_api_key), Depends(current_user)])
def fx_rate(currency: str = "USD", on: str | None = None, db: Session = Depends(get_session)):
    """Cached ECB rate for `currency`->IDR on a date (MOVE-04, D-09).

    A display hint only, for the implied-vs-ECB line next to a two-amount move.
    Cache only: never the vendor, never a default rate. A date with no cache row
    within 7 days answers rate/rate_date null; a weekend carries Friday's
    rate_date back.
    """
    from backend import fx
    try:
        day = date.fromisoformat(on) if on else fx._jakarta_today()
    except ValueError:
        raise HTTPException(status_code=422, detail="on must be a YYYY-MM-DD date")
    found = fx.cached_rate_within(db, currency, day, 7)
    return {
        "currency": currency.strip().upper(), "on": day.isoformat(),
        "rate": None if found is None else str(found[0]),
        "rate_date": None if found is None else found[1].isoformat(),
    }


@app.get("/net-worth", response_model=NetWorth, dependencies=[Depends(require_api_key), Depends(current_user)])
def net_worth_endpoint(db: Session = Depends(get_session)):
    """Composed net-worth payload (D-01/D-02/D-05, NW-01/NW-02) — keyed read.

    liquid side = account_balances() filtered to type='liquid'; investment
    side = portfolio_summary(db).total_value. The coverage-assertion
    ValueError (schema invariant violated — accounts left unclassified) maps
    to 422, never a raw 500 (T-14-07 precedent).
    """
    try:
        result = net_worth(db)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return NetWorth(**result)


def _membership_notes(db: Session) -> list[str]:
    """One sentence per account the viewer lost access to (D-18), newest ending first.

    Built from the account_member delete audit rows naming the viewer, with the account name as
    it was then; an account shared with the viewer again drops out.
    """
    ended = db.execute(
        text("SELECT DISTINCT ON (after->>'account_id') (after->>'account_id')::int AS account_id, "
             "after->>'account_name' AS name, created_at FROM audit_log "
             "WHERE entity = 'account_member' AND operation = 'delete' AND after->>'user_id' = CAST(:uid AS text) "
             "ORDER BY after->>'account_id', created_at DESC, id DESC"),
        scope.uid_params(),
    ).mappings().all()
    visible = set(db.execute(scope.visible_account_ids()).scalars())
    return [
        f"{e['name']} is no longer shared with you (since {e['created_at'].day} {e['created_at']:%b %Y}), "
        "so it's left out of every month."
        for e in sorted((e for e in ended if e["account_id"] not in visible),
                        key=lambda e: e["created_at"], reverse=True)
    ]


@app.get("/cashflow/networth-history", response_model=NetWorthHistoryResponse, dependencies=[Depends(require_api_key), Depends(current_user)])
def networth_history_endpoint(months: int = 72, db: Session = Depends(get_session)):
    """Composed monthly net-worth series (NWH-02) — keyed read, computes on read.

    Nothing is persisted (D-03): every call re-composes the liquid series
    (a plain per-account sum of each month's records) and the investment
    series (carried forward from its last known month) fresh from one
    session. Every row carries both a liquid and an investment sub-object,
    honest or not, so Phase 23's split view can draw either half alone
    (SC4/NWH-06). `months` outside 1-600 raises ValueError in
    monthly_net_worth_series, which maps to 422 here, never a raw 500. A row
    is blank only before the first record or investment value, or when an FX
    rate is missing.
    """
    try:
        result = monthly_net_worth_series(months=months, db=db)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    result["notes"] = _membership_notes(db)
    return result


@app.post("/transactions", response_model=TransactionOut, status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_transaction(payload: TransactionCreate, db: Session = Depends(get_session)):
    after = payload.model_dump(mode="json")
    after["amount"] = str(payload.amount)  # keep the exact Decimal (json mode gives a float)
    try:
        tx = apply_add_transaction(db, after)
        db.commit()
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    db.refresh(tx)
    # New data — invalidate the cached query engine (currency/date context)
    from backend.query import reset_engine
    reset_engine()
    return tx


@app.put("/transactions/{tx_id}", response_model=TransactionOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def update_transaction(tx_id: int, payload: TransactionUpdate, db: Session = Depends(get_session)):
    """Partial-update a transaction (CASH-04). Only supplied fields change."""
    tx = scope.require_transaction(db, tx_id)
    before = {
        "id": tx.id,
        "date": tx.date.isoformat() if tx.date else None,
        "amount": str(tx.amount),
        "currency": tx.currency,
        "category": tx.category,
        "merchant": tx.merchant,
        "notes": tx.notes,
        "account_id": tx.account_id,
        "is_transfer": tx.is_transfer,
    }
    after = payload.model_dump(mode="json", exclude_none=True)
    try:
        apply_edit_transaction(db, tx_id, after, before)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(tx)
    from backend.query import reset_engine
    reset_engine()
    return tx


@app.delete("/transactions/{tx_id}", dependencies=[Depends(require_api_key), Depends(current_user)])
def delete_transaction(tx_id: int, db: Session = Depends(get_session)):
    """Delete a transaction (CASH-04)."""
    tx = scope.require_transaction(db, tx_id)
    before = {
        "id": tx.id,
        "date": tx.date.isoformat() if tx.date else None,
        "amount": str(tx.amount),
        "currency": tx.currency,
        "category": tx.category,
        "merchant": tx.merchant,
        "notes": tx.notes,
        "account_id": tx.account_id,
        "is_transfer": tx.is_transfer,
    }
    try:
        deleted_ids = apply_delete_transaction_or_pair(db, tx_id, before)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"status": "deleted", "deleted_ids": deleted_ids}


_BULK_ACTION_MAX_IDS = 500  # blast-radius cap (T-17-06), mirrors GET /transactions' row cap


def _tx_before_dict(tx: Transaction) -> dict:
    """AuditLog `before` snapshot — same shape update_transaction/delete_transaction
    build inline, with the LOAD-BEARING str(tx.amount) (auditlog-decimal-json-gotcha)."""
    return {
        "id": tx.id,
        "date": tx.date.isoformat() if tx.date else None,
        "amount": str(tx.amount),
        "currency": tx.currency,
        "category": tx.category,
        "merchant": tx.merchant,
        "notes": tx.notes,
        "account_id": tx.account_id,
        "is_transfer": tx.is_transfer,
    }


@app.post(
    "/transactions/bulk-delete",
    response_model=BulkActionResponse,
    dependencies=[Depends(require_api_key), Depends(current_user)],
)
def bulk_delete_transactions(payload: BulkDeleteRequest, db: Session = Depends(get_session)):
    """Atomically delete every listed transaction id (D-03/REC-03).

    Reuses apply_delete_transaction_or_pair (the same pair-aware primitive the
    single DELETE endpoint above already uses) — when a listed id is one leg
    of a transfer, its sibling is looked up and deleted too even though it
    was NOT in `ids` (D-04, critical item #1), no orphan leg. A bad/nonexistent
    id is reported in skipped[] with a reason, never a 500 (T-17-05). One
    db.commit() for the whole batch; one AuditLog delete row per entity
    (written inside the primitive). ids over the 500 cap are rejected before
    any mutation (T-17-06).
    """
    if len(payload.ids) > _BULK_ACTION_MAX_IDS:
        raise HTTPException(
            status_code=422,
            detail=f"Cannot bulk-delete more than {_BULK_ACTION_MAX_IDS} transactions at once",
        )
    deleted: list[int] = []
    skipped: list[dict] = []
    for tx_id in payload.ids:
        if tx_id in deleted:
            continue  # already removed as the sibling leg of an earlier id in this batch
        try:
            tx = scope.require_transaction(db, tx_id)
        except scope.NotFound:
            skipped.append({"id": tx_id, "reason": "not found"})
            continue
        try:
            with db.begin_nested():  # a refusal part-way (an oversell guard) undoes that id's changes
                deleted.extend(apply_delete_transaction_or_pair(db, tx_id, _tx_before_dict(tx)))
        except ValueError as e:
            skipped.append({"id": tx_id, "reason": str(e)})
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return BulkActionResponse(deleted=deleted, skipped=skipped)


@app.post(
    "/transactions/bulk-recategorize",
    response_model=BulkActionResponse,
    dependencies=[Depends(require_api_key), Depends(current_user)],
)
def bulk_recategorize_transactions(payload: BulkRecategorizeRequest, db: Session = Depends(get_session)):
    """Atomically recategorize every listed non-transfer transaction id (D-03/REC-03).

    A transfer leg (tx.is_transfer) is SKIPPED — reported in skipped[] with a
    reason, category left unchanged, never raised on (D-03, critical item #6):
    transfers are system-categorized. One db.commit() for the whole batch;
    one AuditLog edit row per recategorized entity (written inside
    apply_edit_transaction). ids over the 500 cap are rejected before any
    mutation (T-17-06).
    """
    if len(payload.ids) > _BULK_ACTION_MAX_IDS:
        raise HTTPException(
            status_code=422,
            detail=f"Cannot bulk-recategorize more than {_BULK_ACTION_MAX_IDS} transactions at once",
        )
    recategorized: list[int] = []
    skipped: list[dict] = []
    for tx_id in payload.ids:
        try:
            tx = scope.require_transaction(db, tx_id)
        except scope.NotFound:
            skipped.append({"id": tx_id, "reason": "not found"})
            continue
        try:
            _refuse_locked_leg(db, tx)  # first, so a trade's cash leg names the lock, not "transfer leg"
            if tx.is_transfer:
                skipped.append({"id": tx_id, "reason": "transfer leg — system-categorized"})
                continue
            apply_edit_transaction(db, tx_id, {"category": payload.category}, _tx_before_dict(tx), allow_paired=False)
        except ValueError as e:
            skipped.append({"id": tx_id, "reason": str(e)})
            continue
        recategorized.append(tx_id)
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return BulkActionResponse(recategorized=recategorized, skipped=skipped)


@app.post("/transactions/transfer", status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_transfer(payload: TransferCreate, db: Session = Depends(get_session)):
    """Direct (non-agent) liquid<->liquid transfer (CHAT-09/XFER-01).

    Routes through apply_add_transfer — a confirm-free write path parallel to
    the chat proposal flow, gated by require_api_key instead of a token.
    """
    leg_a_after = {
        "account": payload.from_account, "amount": str(-abs(payload.amount)),
        "currency": payload.currency, "date": payload.date, "notes": payload.notes,
    }
    leg_b_after = {
        "account": payload.to_account, "amount": str(abs(payload.amount)),
        # With a to_amount the leg-B currency is the destination account's, not payload.currency.
        "currency": payload.currency if payload.to_amount is None else None,
        "date": payload.date, "notes": payload.notes,
    }
    try:
        leg_a, leg_b = apply_add_transfer(
            db, leg_a_after, leg_b_after,
            to_amount=None if payload.to_amount is None else str(payload.to_amount),
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(leg_a)
    db.refresh(leg_b)
    from backend.query import reset_engine
    reset_engine()
    return {"leg_a_id": leg_a.id, "leg_b_id": leg_b.id, "transfer_pair_id": leg_a.transfer_pair_id}


@app.get("/categories", response_model=list[CategoryNode], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_categories(kind: str | None = None, db: Session = Depends(get_session)):
    """Category tree (keyed read, CAT-01): per-node tx_count is the node's
    OWN direct transaction count only (NOT summed into ancestors — that
    rollup lives in tools.py's spending_by_category for the chat/cashflow
    aggregates, not here); `color` is the row's own value, `effective_color`
    inherits the nearest ancestor's when NULL (D-14). Optional ?kind=
    filters ROOT categories by kind (D-03)."""
    rows = db.execute(
        text("SELECT id, name, parent_id, kind, color, icon, is_system FROM categories ORDER BY name")
    ).fetchall()
    counts = dict(
        db.execute(
            text(
                "SELECT category_id, COUNT(*) FROM transactions "
                "WHERE category_id IS NOT NULL AND account_id IN " + scope.VISIBLE_ACCOUNT_IDS
                + " GROUP BY category_id"
            ),
            scope.uid_params(),
        ).fetchall()
    )
    nodes = {
        r[0]: {
            "id": r[0], "name": r[1], "parent_id": r[2], "kind": r[3],
            "color": r[4], "effective_color": r[4], "icon": r[5], "is_system": r[6],
            "tx_count": counts.get(r[0], 0), "children": [],
        }
        for r in rows
    }
    roots: list[dict] = []
    for r in rows:
        (roots if r[2] is None else nodes[r[2]]["children"]).append(nodes[r[0]])

    def _inherit(node: dict, color: str | None) -> None:
        if node["effective_color"] is None:
            node["effective_color"] = color
        for child in node["children"]:
            _inherit(child, node["effective_color"])

    for root in roots:
        _inherit(root, None)

    if kind:
        roots = [r for r in roots if r["kind"] == kind]
    return roots


@app.post("/categories", status_code=201, dependencies=[Depends(require_api_key), Depends(current_user)])
def create_category(payload: CategoryCreate, db: Session = Depends(get_session)):
    """Create a category (CAT-01). Depth cap + kind/color inheritance
    enforced in apply_add_category; violations surface as 422."""
    try:
        cat = apply_add_category(db, payload.model_dump(mode="json"))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(cat)
    from backend.query import reset_engine
    reset_engine()
    return {
        "id": cat.id, "name": cat.name, "parent_id": cat.parent_id, "kind": cat.kind,
        "color": cat.color, "icon": cat.icon, "is_system": cat.is_system,
    }


@app.put("/categories/{category_id}", dependencies=[Depends(require_api_key), Depends(require_admin)])
def update_category(category_id: int, payload: CategoryUpdate, db: Session = Depends(get_session)):
    """Partial-update a category (CAT-01). System rows only allow color/icon
    changes; re-parenting re-checks the depth cap for the node's subtree
    (apply_edit_category). exclude_unset (not exclude_none) so an explicit
    parent_id is distinguishable from "not provided"."""
    cat = db.get(Category, category_id)
    if cat is None:
        raise HTTPException(status_code=404, detail=f"Category {category_id} not found")
    before = {
        "id": cat.id, "name": cat.name, "parent_id": cat.parent_id,
        "kind": cat.kind, "color": cat.color, "icon": cat.icon,
    }
    try:
        apply_edit_category(db, category_id, payload.model_dump(mode="json", exclude_unset=True), before)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    db.refresh(cat)
    from backend.query import reset_engine
    reset_engine()
    return {
        "id": cat.id, "name": cat.name, "parent_id": cat.parent_id, "kind": cat.kind,
        "color": cat.color, "icon": cat.icon, "is_system": cat.is_system,
    }


@app.delete("/categories/{category_id}", dependencies=[Depends(require_api_key), Depends(require_admin)])
def delete_category(category_id: int, reassign_to: int | None = None, db: Session = Depends(get_session)):
    """Delete a category with reassign-then-delete (CAT-02, Pitfall 3).

    - System row (Transfer/Uncategorized) -> 422 always (D-04).
    - Has subcategories -> 422 always, WITH child_count alongside
      affected_count: reassign_to only ever moves TRANSACTIONS, never
      subcategories, so a category with children can never be deleted via
      this endpoint (merge/re-parent the children first).
    - Leaf with transactions and no reassign_to -> 422 with affected_count.
    - reassign_to set -> transactions reassigned + source deleted in ONE
      audited helper call (apply_delete_category), mirroring
      apply_delete_account (WARNING 1 fix carried over from accounts).
    """
    cat = db.get(Category, category_id)
    if cat is None:
        raise HTTPException(status_code=404, detail=f"Category {category_id} not found")
    if cat.is_system:
        raise HTTPException(status_code=422, detail="System categories (Transfer/Uncategorized) cannot be deleted")
    before = {
        "id": cat.id, "name": cat.name, "parent_id": cat.parent_id,
        "kind": cat.kind, "color": cat.color, "icon": cat.icon,
    }

    tx_count = int(
        db.execute(
            text("SELECT COUNT(*) FROM transactions WHERE category_id = :cid"), {"cid": category_id}
        ).scalar() or 0
    )
    child_count = int(
        db.execute(
            text("SELECT COUNT(*) FROM categories WHERE parent_id = :cid"), {"cid": category_id}
        ).scalar() or 0
    )

    if child_count > 0:
        raise HTTPException(
            status_code=422,
            detail={
                "message": f"{child_count} subcategories use this category — remove or re-parent them first",
                "affected_count": tx_count,
                "child_count": child_count,
            },
        )

    if tx_count > 0:
        if reassign_to is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": f"{tx_count} transactions use this category — reassign or delete them first",
                    "affected_count": tx_count,
                },
            )
        target = db.get(Category, reassign_to)
        if target is None:
            raise HTTPException(status_code=404, detail=f"Reassign target category {reassign_to} not found")

    try:
        reassigned = apply_delete_category(db, category_id, before, reassign_to=reassign_to)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"status": "deleted", "reassigned": reassigned}


@app.get("/categories/{name}/affected-count", response_model=AffectedCountResponse, dependencies=[Depends(require_api_key), Depends(require_admin)])
def category_affected_count(name: str, db: Session = Depends(get_session)):
    """Count of transactions in a category AND its descendants (keyed read,
    D-09). Unknown name -> 0 (matches the pre-hierarchy endpoint's behavior
    of never 404ing on a read)."""
    row = db.execute(text("SELECT id FROM categories WHERE name = :name LIMIT 1"), {"name": name}).first()
    if row is None:
        return AffectedCountResponse(category=name, affected_count=0)
    count = int(
        db.execute(
            text(
                "WITH RECURSIVE descendants AS ("
                "  SELECT id FROM categories WHERE id = :cat_id"
                "  UNION ALL"
                "  SELECT c.id FROM categories c JOIN descendants d ON c.parent_id = d.id"
                ") SELECT COUNT(*) FROM transactions WHERE category_id IN (SELECT id FROM descendants)"
            ),
            {"cat_id": row[0]},
        ).scalar()
        or 0
    )
    return AffectedCountResponse(category=name, affected_count=count)


@app.post("/categories/rename", dependencies=[Depends(require_api_key), Depends(require_admin)])
def rename_category(req: CategoryRenameRequest, db: Session = Depends(get_session)):
    """Rename a category (single-row UPDATE, D-11); ValueError (ambiguous
    name, missing name, system row, or name collision) -> 422."""
    try:
        count = apply_rename_category(db, req.old_name, req.new_name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"old_name": req.old_name, "new_name": req.new_name, "affected_count": count}


@app.post("/categories/merge", dependencies=[Depends(require_api_key), Depends(require_admin)])
def merge_category(req: CategoryMergeRequest, db: Session = Depends(get_session)):
    """Merge one category into another (D-11); ValueError (ambiguous/missing
    name, system row, or source has children) -> 422."""
    try:
        count = apply_merge_category(db, req.from_name, req.into_name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    db.commit()
    from backend.query import reset_engine
    reset_engine()
    return {"from_name": req.from_name, "into_name": req.into_name, "affected_count": count}


@app.get("/settings", response_model=SettingsOut, dependencies=[Depends(require_api_key), Depends(current_user)])
def read_settings(db: Session = Depends(get_session), p: users.Principal = Depends(current_user)):
    """Effective settings (DB overrides env defaults). Public — keys masked (UI-03).

    llm_model and price_data_source are null for non-admins (D-18): they are
    server-wide choices only the admin may see or change; base_currency stays
    a string for everyone."""
    eff = get_effective_settings(db)
    if not p.is_admin:
        eff = {**eff, "llm_model": None, "price_data_source": None}
    return eff


@app.get("/settings/ollama-models", dependencies=[Depends(require_api_key), Depends(require_admin)])
def ollama_models():
    """Models installed in Ollama at OLLAMA_BASE_URL, for the Settings picker (261122-omp).

    502 when Ollama doesn't answer; the UI then falls back to a typed name.
    """
    import os

    import ollama

    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    try:
        listed = ollama.Client(host=base_url, timeout=5).list()
    except Exception as e:
        logger.warning("ollama model list failed: %s", type(e).__name__)
        raise HTTPException(status_code=502, detail="Couldn't reach Ollama.")
    return sorted(
        (
            {
                "name": m.model,
                "size": m.size,
                "parameter_size": m.details.parameter_size if m.details else None,
            }
            for m in listed.models
        ),
        key=lambda m: m["name"],
    )


@app.put("/settings", response_model=SettingsOut, dependencies=[Depends(require_api_key), Depends(require_admin)])
def write_settings(patch: SettingsUpdate, db: Session = Depends(get_session)):
    """Partial-update settings (auth-protected). Blank/absent key fields keep the
    existing stored value (UI-03, UI-04). Re-runs configure_llm() + reset_engine()
    when an LLM-relevant field changed, so the next chat request uses it."""
    # Defer the settings commit so it lands in the same transaction as the
    # audit row below — a crash between the two must not leave a persisted
    # settings change with no audit trail.
    changed_llm = upsert_settings(db, patch.model_dump(exclude_none=True), commit=False)

    audit_after = patch.model_dump(exclude_none=True)
    db.add(AuditLog(entity="settings", entity_id=None, operation="update",
                    before=None, after=audit_after))
    db.commit()

    if changed_llm:
        from backend.config import configure_llm
        from backend.query import reset_engine
        configure_llm(overrides=get_effective_settings(db))
        reset_engine()

    return get_effective_settings(db)


@app.post("/import", response_model=ImportResponse, dependencies=[Depends(require_api_key), Depends(current_user)])
async def import_csv(file: UploadFile = File(...), db: Session = Depends(get_session)):
    raw = await file.read()
    try:
        text_content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "File is not valid UTF-8 text")
    try:
        parsed, inserted, skipped, currency = import_csv_text(db, text_content)
    except ValueError as e:
        raise HTTPException(422, str(e))
    from backend.query import reset_engine
    reset_engine()
    return ImportResponse(parsed=parsed, inserted=inserted, skipped=skipped, currency=currency)


@app.post("/query-stream", dependencies=[Depends(require_api_key), Depends(current_user)])
async def query_stream(req: QueryRequest):
    """Stream agent reasoning as SSE events (CHAT-01, D-08).

    One run per thread: no thread_id starts a new thread, an unknown id is 404,
    a second request while the thread's run is active is 409 before any
    streaming starts (D-05, D-16). The key is required (D-18, REL-08).
    The run is server-owned: a detached pump drives it and this response is
    only a subscriber, so a disconnect detaches and the turn runs on; only the
    cancel route stops it (D-05, D-06). The stream opens with the thread event
    then the run event.

    `replace_from` (a user message id; regenerate and edit-and-resend, Phase 37
    D-18) truncates the thread from that message: 409 when the thread's run is
    active (checked first), 422 for a missing thread_id or a target that is not
    a user message of the thread, 409 when a proposal on the removed turns was
    already applied. Otherwise pending chat proposals there are superseded.

    `attachment_ids` bind to this question; an id from another thread (or ids
    without a thread_id) is 422 and nothing is stored (Phase 39 D-03).

    `mcp_server_ids` choose the external MCP servers of a NEW thread; an unknown id
    is 422 and nothing is stored. For an existing thread they are ignored (PC-03).
    """
    from backend import chat_service, query
    try:
        run = await chat_service.start_turn(
            req.question, req.thread_id, req.replace_from, req.attachment_ids, req.mcp_server_ids
        )
    except LookupError:
        raise HTTPException(404, "Thread not found")
    except chat_service.ReplaceConflict:
        raise HTTPException(409, "This answer's changes were already applied")
    except query.RunCapReached:
        raise HTTPException(
            503, "monai is busy with other chats - try again in a minute", headers={"Retry-After": "60"}
        )
    except ValueError as e:
        raise HTTPException(422, str(e))
    if run is None:
        raise HTTPException(
            status_code=409, detail="A run is already in progress for this conversation"
        )
    return StreamingResponse(
        query.run_stream(run),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/query-stream/{run_id}/cancel", dependencies=[Depends(require_api_key), Depends(current_user)])
async def cancel_query_stream(run_id: uuid.UUID):
    """Stop a run and reject its still-pending chat proposals (D-08, D-09, D-11).

    Works for the active run or the last-finished one (a Stop that lands just
    after the answer still rejects, and flips the persisted answer to
    cancelled so it is never replayed, D-06a). Only chat-channel pending
    proposals are rejected, with no audit row, exactly like
    POST /proposals/{id}/reject. The key is MONAI_API_KEY only: rejecting chat
    proposals is already within that key's authority, so this adds none. The
    approver allowlist is deliberately untouched. Unknown or superseded run id
    is 404.
    """
    from backend import chat_service, query
    run = query.find_run(str(run_id))
    if run is None:
        raise HTTPException(404, "Run not found")
    rejected = await query.stop_run(run)
    # stop_run sets `stopped` before its first await, so a message not yet
    # persisted is written as cancelled; one already persisted is flipped here.
    if run.assistant_message_id is not None:
        await asyncio.to_thread(chat_service.mark_cancelled, run.assistant_message_id)
    return {"rejected": rejected}


def _thread_detail_sync(thread_id: uuid.UUID) -> dict | None:
    from backend import chat_service
    with get_session_sync() as db:
        return chat_service.thread_detail(db, thread_id)


def _delete_thread_sync(thread_id: uuid.UUID) -> bool:
    from backend import chat_service
    with get_session_sync() as db:
        return chat_service.delete_thread(db, thread_id)


@app.get("/threads", response_model=list[ThreadOut], dependencies=[Depends(require_api_key), Depends(current_user)])
def list_threads(db: Session = Depends(get_session)):
    """Threads newest first, capped at 200 (D-18). Key required even for GET."""
    from backend import chat_service
    return chat_service.list_threads(db)


@app.get(
    "/threads/{thread_id}",
    response_model=ThreadDetailOut,
    dependencies=[Depends(require_api_key), Depends(current_user)],
)
async def get_thread(thread_id: uuid.UUID):
    """Messages in seq order with live proposal status and the active run, if any.

    The response model has no token or code field (T-02-07, D-16).
    """
    from backend import chat_service, query
    # D-17a: ownership before the registry, so a foreign id reads like a missing one.
    if not await asyncio.to_thread(chat_service.visible_thread, thread_id):
        raise HTTPException(404, "Thread not found")
    # WR-08: registry first. A run that finished before this read has already
    # persisted (persist precedes release), so the detail read below includes it.
    run = query._ACTIVE.get(str(thread_id))
    detail = await asyncio.to_thread(_thread_detail_sync, thread_id)
    if detail is None:
        raise HTTPException(404, "Thread not found")
    detail["active_run"] = {"run_id": run.id} if run is not None else None
    return detail


@app.patch(
    "/threads/{thread_id}",
    response_model=ThreadOut,
    dependencies=[Depends(require_api_key), Depends(current_user)],
)
def rename_thread(
    thread_id: uuid.UUID, body: ThreadTitleUpdate, db: Session = Depends(get_session)
):
    from backend import chat_service
    try:
        out = chat_service.rename_thread(db, thread_id, body.title)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if out is None:
        raise HTTPException(404, "Thread not found")
    return out


@app.delete("/threads/{thread_id}", status_code=204, dependencies=[Depends(require_api_key), Depends(current_user)])
async def delete_thread(thread_id: uuid.UUID):
    """Delete a thread; messages cascade, proposals keep their rows (D-18)."""
    from backend import chat_service, query
    if not await asyncio.to_thread(chat_service.visible_thread, thread_id):
        raise HTTPException(404, "Thread not found")  # before the 409, so a foreign id leaks nothing (D-17a)
    if str(thread_id) in query._ACTIVE:
        raise HTTPException(409, "A run is in progress for this thread; stop it first")
    if not await asyncio.to_thread(_delete_thread_sync, thread_id):
        raise HTTPException(404, "Thread not found")
    query._LAST.pop(str(thread_id), None)  # WR-07: drop the deleted thread's replay buffer
    return Response(status_code=204)


COMPACT_TIMEOUT_SECONDS = 120  # bounds the whole multi-chunk /compact; each chunk is saved by its CAS write

_THREAD_BUSY = "A run or compaction is in progress for this thread"


@app.post("/threads/{thread_id}/compact", dependencies=[Depends(require_api_key), Depends(current_user)])
async def compact_thread_route(thread_id: uuid.UUID):
    """Summarise every complete pair after the boundary now (D-23). Returns flags only."""
    from backend import chat_service
    if not await asyncio.to_thread(chat_service.visible_thread, thread_id):
        raise HTTPException(404, "Thread not found")
    if chat_service.thread_busy(str(thread_id)):
        raise HTTPException(409, _THREAD_BUSY)
    try:
        async with asyncio.timeout(COMPACT_TIMEOUT_SECONDS):
            res = await chat_service.compact_thread(thread_id, everything=True)
    except chat_service.ThreadBusy:
        raise HTTPException(409, _THREAD_BUSY)
    except Exception as e:  # fixed message: never the provider's text
        logger.warning("compact failed: %s", type(e).__name__)
        raise HTTPException(503, "Couldn't compact this chat right now. Try again later.")
    if res is None:
        raise HTTPException(404, "Thread not found")
    return res


@app.post("/threads/{thread_id}/clear", dependencies=[Depends(require_api_key), Depends(current_user)])
async def clear_thread_route(thread_id: uuid.UUID):
    """Start fresh without deleting: every message stays, none is replayed (D-24)."""
    from backend import chat_service
    if not await asyncio.to_thread(chat_service.visible_thread, thread_id):
        raise HTTPException(404, "Thread not found")
    if chat_service.thread_busy(str(thread_id)):
        raise HTTPException(409, _THREAD_BUSY)
    res = await asyncio.to_thread(chat_service.clear_thread, thread_id)
    if res is None:
        raise HTTPException(404, "Thread not found")
    return res


@app.get("/threads/{thread_id}/stream", dependencies=[Depends(require_api_key), Depends(current_user)])
async def thread_stream(thread_id: uuid.UUID):
    """Re-attach to the thread's active or last-finished run (D-07).

    Any API-key holder (including MCP clients) can call this, so replay strips
    every proposal token (D-08). A finished run is replayed from _LAST until the
    thread's next run. 204 when there is none.
    """
    from backend import chat_service, query
    if not await asyncio.to_thread(chat_service.visible_thread, thread_id):
        return Response(status_code=204)  # a foreign id reads like a missing one (D-17a)
    key = str(thread_id)
    run = query._ACTIVE.get(key) or query._LAST.get(key)
    if run is None:
        return Response(status_code=204)
    return StreamingResponse(
        query.subscribe(run, redact=True),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Proposal executor — applies payload rows atomically and writes audit_log
# ---------------------------------------------------------------------------

def _execute_proposal_payload(db: Session, proposal: Proposal) -> None:
    """Apply all operations in a proposal's payload to the target tables.

    Writes one AuditLog row per affected row. Called inside the confirm
    endpoint's single db.commit() — never commits independently (CHAT-06).
    All SQL is parameterized (correctness-by-construction mandate).
    """
    payload = proposal.payload
    operation = payload.get("operation", "")
    rows = payload.get("rows", [])
    # D-20: skip is owner-set on the row (never in `after`, which hits AuditLog).
    # The non-empty guard keeps legacy empty-rows proposals approvable.
    if operation == "add_transaction" and rows and all(r.get("skip") for r in rows):
        raise ValueError(ALL_SKIPPED_MSG)

    for row in rows:
        if operation == "add_transaction" and row.get("skip"):
            continue
        before = row.get("before")
        after = row.get("after")

        if operation == "add_transaction":
            apply_add_transaction(db, after)

        elif operation == "edit_transaction":
            apply_edit_transaction(db, row.get("id"), after, before)

        elif operation == "delete_transaction":
            apply_delete_transaction_or_pair(db, row.get("id"), before)

        elif operation == "add_account":
            apply_add_account(db, after)

        elif operation == "edit_account":
            apply_edit_account(db, row.get("id"), after, before)

        elif operation == "delete_account":
            apply_delete_account(db, row.get("id"), before)

        elif operation == "rename_category":
            apply_rename_category(db, row.get("old_name"), row.get("new_name"))

        elif operation == "merge_category":
            apply_merge_category(db, row.get("from_name"), row.get("into_name"))

        elif operation == "add_holding":
            apply_add_holding(db, after)

        elif operation == "edit_holding":
            apply_edit_holding(db, row.get("id"), after, before)

        elif operation == "delete_holding":
            apply_delete_holding(db, row.get("id"), before)

        elif operation in (
            "add_transfer", "add_funded_buy",
            "add_funded_sell", "add_balance_adjustment", "add_coupon",
        ):
            # Malformed/mismatched payload keys must surface as a clean 422,
            # never an unhandled KeyError -> 500 (Pitfall 3, autonomous
            # decision 4) — the confirm endpoint already maps ValueError to 422.
            try:
                if operation == "add_transfer":
                    apply_add_transfer(db, after["leg_a"], after["leg_b"], to_amount=after.get("to_amount"))

                elif operation == "add_funded_buy":
                    apply_add_funded_buy(db, after)

                elif operation == "add_funded_sell":
                    apply_add_funded_sell(db, after)

                elif operation == "add_balance_adjustment":
                    apply_add_balance_adjustment(db, row["account_id"], row["target_balance"])

                elif operation == "add_coupon":
                    apply_add_coupon(db, after)
            except (KeyError, TypeError) as e:
                raise ValueError(f"malformed payload for {operation!r}: {e}")

        else:
            raise ValueError(f"Unknown proposal operation: {operation!r}")


# ---------------------------------------------------------------------------
# Proposal endpoints
# ---------------------------------------------------------------------------

@app.get("/proposals", dependencies=[Depends(require_api_key), Depends(current_user)])
def list_proposals(
    status: str = "pending",
    is_approver: bool = Depends(optional_approver),
    db: Session = Depends(get_session),
):
    """List proposals by status. Public endpoint (D-20, auth deferred).

    Lazy expiry runs first (D-11), so a proposal past expires_at never reads as
    pending. The token is never serialized; `code` appears only on channel mcp
    rows and only when the request carries a valid approver key. No
    response_model: it cannot vary per request, so each item serializes its own
    model's fields.

    Pending add_transaction/add_transfer payload rows each carry an additive
    `duplicates` list (advisory flags, computed on read, Phase 33 renders them);
    it lives on a deep copy and is never written to the stored payload.
    """
    expire_stale(db)
    rows = db.query(Proposal).filter(
        Proposal.status == status, scope.proposal_audience()
    ).order_by(desc(Proposal.created_at)).all()
    me = scope.current_user_id()
    items = [
        ProposalApproverOut.model_validate(p)
        if is_approver and p.channel == "mcp" and p.created_by_user_id == me  # the code stays with its creator (D-20)
        else ProposalOut.model_validate(p)
        for p in rows
    ]
    names = {
        u["id"]: u["username"]
        for u in db.execute(
            text("SELECT id, username FROM users WHERE id = ANY(:ids)"),
            {"ids": list({i for p in rows for i in (p.created_by_user_id, p.decided_by_user_id) if i is not None})},
        ).mappings()
    }
    for p, item in zip(rows, items):
        item.created_by, item.decided_by = names.get(p.created_by_user_id), names.get(p.decided_by_user_id)
        item.shared = bool(p.scope_account_ids)
    _attach_chat_provenance(db, rows, items)
    if status == "pending":
        flags = duplicate_flags(db, rows)
        for item in items:
            if item.id in flags:
                item.payload = copy.deepcopy(item.payload)
                for row, row_flags in zip(item.payload.get("rows") or [], flags[item.id]):
                    row["duplicates"] = row_flags
    return items


def _attach_chat_provenance(db: Session, rows: list, items: list) -> None:
    """Set thread_id and request on items whose proposal came from a chat turn (261121-m17).

    request is the closest user message before the proposal's assistant message
    in the same thread, cut to 200 characters. One query per linked proposal;
    the Inbox holds a handful. Only the thread's owner gets either field.
    """
    from backend.models import Message

    for proposal, item in zip(rows, items):
        if proposal.message_id is None:
            continue
        msg = db.get(Message, proposal.message_id)
        if msg is None:
            continue
        try:
            scope.require_thread(db, msg.thread_id)  # the chat text stays with the thread's owner (D-12)
        except scope.NotFound:
            continue
        ask = (
            db.query(Message.content)
            .filter(Message.thread_id == msg.thread_id, Message.seq < msg.seq, Message.role == "user")
            .order_by(desc(Message.seq))
            .limit(1)
            .scalar()
        )
        item.thread_id = msg.thread_id
        item.request = ask[:200] if ask else None


# Must stay above any GET route with a path parameter under /proposals so the
# literal path wins (D-21).
@app.get("/proposals/counts", dependencies=[Depends(require_api_key), Depends(current_user)])
def proposal_counts(db: Session = Depends(get_session)) -> dict[str, int]:
    """Pending proposal count for the sidebar badge, after lazy expiry. Public."""
    expire_stale(db)
    n = db.query(func.count(Proposal.id)).filter(
        Proposal.status == "pending", scope.proposal_audience()
    ).scalar()
    return {"pending": n}


@app.patch(
    "/proposals/{proposal_id}/rows/{index}",
    response_model=ProposalOut,
    dependencies=[Depends(require_approver_key), Depends(require_session)],
)
def skip_proposal_row(
    proposal_id: uuid.UUID,
    index: int,
    req: RowSkipRequest,
    db: Session = Depends(get_session),
):
    """Skip a pending transaction-batch row and/or set its category. Approver key only.

    Owner-only: MCP cannot skip or edit (the route stays behind require_approver_key).
    Phase 33 Inbox calls this through the proxy allowlist. Skips are not carried
    across a replace (D-16). A category must be an existing one (any case, stored
    canonical); null or blank clears it. Editing drops the row's category_suggested.
    """
    try:
        proposal = scope.require_proposal(db, proposal_id, lock=True)  # audience checked after the row lock (D-06)
    except scope.NotFound:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if (decided := _decided_conflict(db, proposal)) is not None:
        raise decided
    _require_pending(proposal)
    rows = proposal.payload.get("rows", [])
    if proposal.payload.get("operation") == "add_coupon":  # 261117-rw1: Edit amount, nothing else
        if req.skip is not None or "category" in req.model_fields_set or req.amount is None:
            raise HTTPException(status_code=422, detail="A coupon row only takes an amount")
        if index != 0 or len(rows) != 1:
            raise HTTPException(status_code=422, detail="Row index out of range")
        rows[0]["after"]["amount"] = str(req.amount)
        flag_modified(proposal, "payload")
        db.commit()
        return proposal
    if req.amount is not None:
        raise HTTPException(status_code=422, detail="Only a coupon's amount can be edited")
    if proposal.payload.get("operation") != "add_transaction":
        raise HTTPException(status_code=422, detail="Only transaction batches have skippable rows")
    if not 0 <= index < len(rows):
        raise HTTPException(status_code=422, detail="Row index out of range")
    if req.skip is None and "category" not in req.model_fields_set:
        raise HTTPException(status_code=422, detail="Send skip or category")
    if req.skip is not None:
        rows[index]["skip"] = req.skip
    if "category" in req.model_fields_set:
        after = rows[index].get("after")
        if not isinstance(after, dict):
            raise HTTPException(status_code=422, detail="Row has no editable fields")
        name = (req.category or "").strip()
        if name:
            _, cats = _load_refs(db)
            if name.casefold() not in cats:
                raise HTTPException(status_code=422, detail="Unknown category")
            name = cats[name.casefold()]
        after["category"] = name or None
        rows[index].pop("category_suggested", None)  # row level, beside skip; never in `after` (AuditLog)
    flag_modified(proposal, "payload")
    db.commit()
    return proposal


LOST_ACCESS = "You no longer have access to an account this change touches. Nothing was changed."


def _decided_conflict(db: Session, proposal: Proposal) -> DecidedConflict | None:
    """The 409 for a proposal a person already confirmed or rejected, naming them (D-08); else None.

    A system move (superseded, expired) or a decision with no recorded decider returns None,
    so the callers' old status text applies. The MCP path keeps _require_pending unchanged.
    """
    if proposal.status not in ("confirmed", "rejected") or proposal.decided_by_user_id is None:
        return None
    name = db.execute(text("SELECT username FROM users WHERE id = :d"), {"d": proposal.decided_by_user_id}).scalar()
    if name is None:
        return None
    verb = "approved" if proposal.status == "confirmed" else "rejected"
    return DecidedConflict({"detail": f"Already {verb} by {name}", "status": proposal.status, "decided_by": name})


def _require_pending(proposal: Proposal) -> None:
    """Status/expiry checks shared by /confirm, /approve, the skip route and the MCP code path.

    status "expired" -> 410; any other non-pending status -> 409; now >
    expires_at -> 410 (no status write here; reads flip it lazily).
    """
    if proposal.status == "expired":
        raise HTTPException(status_code=410, detail="Proposal expired — ask again to redo this")
    if proposal.status != "pending":
        raise HTTPException(status_code=409, detail=f"Proposal already {proposal.status}")
    if datetime.now(timezone.utc) > proposal.expires_at:
        raise HTTPException(status_code=410, detail="Proposal expired — ask again to redo this")


def _execute_and_commit(db: Session, proposal: Proposal) -> Proposal:
    """The one executor for token, approver-key and MCP-code approval (D-10).

    Execute payload + audit_log rows + transition to confirmed in one commit,
    then reset the query engine. Raises HTTPException 422/500 after rollback.
    """
    # Records the apply creates take this proposal as their proposal_id (migration 028).
    token = scope.CURRENT_PROPOSAL_ID.set(proposal.id)
    try:
        # Re-resolve the touched accounts as the approver; apply_add_transaction would otherwise create a missing one.
        if proposal.scope_account_ids and sorted(
            scope.proposal_scope_ids(db, proposal.operation, proposal.payload)
        ) != sorted(proposal.scope_account_ids):
            raise ValueError(LOST_ACCESS)
        _execute_proposal_payload(db, proposal)
        transition(proposal, "confirmed")
        db.commit()
    except ValueError as e:
        # IN-02: delegated apply_* helpers raise ValueError for domain errors
        # (currency mismatch, "Holding not found", bad range) — map to 422 like
        # every direct REST write endpoint, not a generic 500.
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    except scope.NotFound as e:
        # A row that is gone or no longer visible at confirm time is the caller's refusal, not a crash.
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=f"Conflicts with an existing record: {e.orig}")
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Write failed: {e}")
    finally:
        scope.CURRENT_PROPOSAL_ID.reset(token)

    from backend.query import reset_engine
    reset_engine()
    return proposal


def _apply_proposal(db: Session, proposal_id: uuid.UUID, token: str | None) -> Proposal:
    """Shared lock/check/execute core for /confirm and /approve (D-16).

    Check order (D-13, Pitfall 3 — prevents replay):
      1. Load by id with SELECT ... FOR UPDATE (WRITE-02) -> 404 if missing;
         a concurrent confirm/approve/reject waits on this lock, then sees the
         committed status
      2. token path only: channel != "chat" -> 403 (never token-confirmable)
      3. status "expired" -> 410; any other non-pending status -> 409
      4. now > expires_at -> 410 (no status write here; reads flip it lazily)
      5. token path only: hmac.compare_digest(token) -> 401 if wrong
      6. Execute payload + audit_log rows + transition to confirmed (one commit)

    `token is None` is the approver path: it skips the channel and token checks.
    """
    try:
        proposal = scope.require_proposal(db, proposal_id, lock=True)  # audience checked after the row lock (D-06)
    except scope.NotFound:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if token is not None and proposal.channel != "chat":
        raise HTTPException(
            status_code=403, detail="Token confirm is chat-only; approve this proposal in monai"
        )
    if (decided := _decided_conflict(db, proposal)) is not None:
        raise decided
    _require_pending(proposal)
    if token is not None and not hmac.compare_digest(token.encode(), proposal.token.encode()):
        raise HTTPException(status_code=401, detail="Invalid confirmation token")
    return _execute_and_commit(db, proposal)


@app.post(
    "/proposals/{proposal_id}/confirm",
    response_model=ProposalOut,
    dependencies=[Depends(require_api_key), Depends(current_user)],
)
def confirm_proposal(
    proposal_id: uuid.UUID,
    req: ConfirmRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_session),
):
    """Apply a pending chat proposal by token. Requires API key + valid token.

    Check order (D-13): API key 401 -> 404 -> channel != chat 403 ->
    status 409 (expired 410) -> expiry 410 -> token 401 -> execute. A non-chat
    proposal is never token-confirmable; use /approve with the approver key.
    """
    out = _apply_proposal(db, proposal_id, req.token)
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return out


@app.post(
    "/proposals/{proposal_id}/approve",
    response_model=ProposalOut,
    dependencies=[Depends(require_approver_key), Depends(require_session)],
)
def approve_proposal(proposal_id: uuid.UUID, background: BackgroundTasks, db: Session = Depends(get_session)):
    """Apply a pending proposal of any channel. Approver key only, no token
    (APPR-01, D-16); same lock/check/execute core as /confirm."""
    out = _apply_proposal(db, proposal_id, None)
    background.add_task(refresh_today_snapshot_job, scope.current_user_id())
    return out


@app.post("/proposals/{proposal_id}/reject", response_model=ProposalOut, dependencies=[Depends(require_session)])
def reject_proposal(
    proposal_id: uuid.UUID,
    key_scope: str = Depends(require_reject_scope),
    db: Session = Depends(get_session),
):
    """Reject a pending proposal. No target mutation; no audit row.

    Key scopes (D-17): MONAI_API_KEY rejects chat proposals only (403 for any
    other channel); MONAI_APPROVER_KEY rejects any channel. A wrong approver
    header is 401 even with a valid API key. The row is loaded with
    SELECT ... FOR UPDATE (WRITE-02), so a concurrent confirm or reject waits
    here, then sees the committed status. An expired status is 409
    "Proposal already expired"; a pending row past expires_at still rejects (D-24).
    """
    try:
        proposal = scope.require_proposal(db, proposal_id, lock=True)  # audience checked after the row lock (D-06)
    except scope.NotFound:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if key_scope == "chat" and proposal.channel != "chat":
        raise HTTPException(
            status_code=403, detail="Rejecting a non-chat proposal requires the approver key"
        )
    if (decided := _decided_conflict(db, proposal)) is not None:
        raise decided
    if proposal.status != "pending":
        raise HTTPException(status_code=409, detail=f"Proposal already {proposal.status}")
    transition(proposal, "rejected")
    db.commit()
    return proposal
