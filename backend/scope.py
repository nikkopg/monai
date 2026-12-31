"""
Request-scoped acting user (Phase 46).

`backend.auth.current_user` sets CURRENT_USER_ID once per request. Phase 48 adds
as_user and the visible-set SQL fragments here; every scoped read takes the acting
user from current_user_id() and raises when there is none.

Phase 49 adds the owned-account set and the owner-only loader: a write reads through the same
loaders as a read, and `owner_user_id` alone decides the structural writes (rename, currency,
type, delete, members). The writable record set is the visible set and has no second name.
"""

import contextlib
import contextvars
import uuid

import sqlalchemy as sa

# Same shape as tools.CURRENT_TURN_ID: asyncio tasks, asyncio.to_thread, anyio's
# worker threads and Starlette's sync-route threadpool all carry the context.
CURRENT_USER_ID: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id", default=None
)

# The proposal being applied; Transaction.proposal_id defaults to it, so no apply_* signature changes.
CURRENT_PROPOSAL_ID: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "current_proposal_id", default=None
)


def current_user_id() -> int:
    uid = CURRENT_USER_ID.get()
    if uid is None:
        raise RuntimeError("no user in context")
    return uid


def require_admin(reason: str) -> None:
    """The admin gate for writes and tools that a proposal may confirm later.

    Raises ValueError(reason) unless the acting user is an active admin; a missing user in
    context raises like every scoped read. users is imported here to avoid an import cycle."""
    from backend import users

    if not users.is_admin(current_user_id()):
        raise ValueError(reason)


@contextlib.contextmanager
def as_user(uid: int):
    """Run the block as `uid`; the previous value comes back on exit, including on an exception."""
    token = CURRENT_USER_ID.set(uid)
    try:
        yield
    finally:
        CURRENT_USER_ID.reset(token)


# Accounts the acting user owns or holds an account_members row for. EXISTS, never a join
# on account_members: a shared account with two members must still be counted once.
VISIBLE_ACCOUNT_IDS = (
    "(SELECT a.id FROM accounts a WHERE a.owner_user_id = :uid "
    "OR EXISTS (SELECT 1 FROM account_members m WHERE m.account_id = a.id AND m.user_id = :uid))"
)


# Accounts the acting user owns: the authority for structural writes on an account (D-04).
OWNED_ACCOUNT_IDS = "(SELECT a.id FROM accounts a WHERE a.owner_user_id = :uid)"


# Platforms are never shared: the owner column is the whole predicate.
OWNED_PLATFORM_IDS = "(SELECT p.id FROM platforms p WHERE p.owner_user_id = :uid)"


def uid_params(params: dict | None = None) -> dict:
    """Bind :uid for the fragments above; raises with no user in context."""
    params = {} if params is None else params
    params["uid"] = current_user_id()
    return params


# ORM twins of the fragments. backend.models imports this module, so the models come in lazily.
_MEMBERS = sa.table("account_members", sa.column("account_id"), sa.column("user_id"))


def visible_account_ids() -> sa.Select:
    from backend.models import Account

    uid = current_user_id()
    member = sa.exists().where(_MEMBERS.c.account_id == Account.id, _MEMBERS.c.user_id == uid)
    return sa.select(Account.id).where(sa.or_(Account.owner_user_id == uid, member))


def owned_account_ids() -> sa.Select:
    from backend.models import Account

    return sa.select(Account.id).where(Account.owner_user_id == current_user_id())


def owned_platform_ids() -> sa.Select:
    from backend.models import Platform

    return sa.select(Platform.id).where(Platform.owner_user_id == current_user_id())


class NotFound(LookupError):
    """A row that is missing or not visible to the acting user; the two read the same (D-17)."""


def _load(db, model, pk, label: str, owner):
    """The row, or NotFound. `owner(db, row)` gives the user id the row belongs to."""
    uid = current_user_id()
    row = db.get(model, pk)
    if row is None or owner(db, row) != uid:
        raise NotFound(f"{label} {pk} not found")
    return row


def require_account(db, account_id: int):
    from backend.models import Account

    current_user_id()
    row = db.get(Account, account_id)
    if row is None or db.execute(visible_account_ids().where(Account.id == account_id)).first() is None:
        raise NotFound(f"Account {account_id} not found")
    return row


def require_owned_account(db, account_id: int, reason: str):
    """A visible account the caller owns. Missing or invisible: NotFound; visible but not owned: ValueError(reason)."""
    row = require_account(db, account_id)
    if row.owner_user_id != current_user_id():
        raise ValueError(reason)
    return row


def require_transaction(db, tx_id: int):
    """A record whose account the caller can see (members use a shared account's records fully)."""
    from backend.models import Account, Transaction

    current_user_id()
    row = db.get(Transaction, tx_id)
    if (row is None or row.account_id is None
            or db.execute(visible_account_ids().where(Account.id == row.account_id)).first() is None):
        raise NotFound(f"Transaction {tx_id} not found")
    return row


def resolve_writable_account(db, name: str):
    """The one exact-name resolver on write paths: the caller's visible account called `name`, or None.
    Another user's account reads as missing (D-05); two visible matches raise, a write never picks one."""
    from backend.models import Account

    hits = db.query(Account).filter(Account.name == name, Account.id.in_(visible_account_ids())).all()
    if len(hits) > 1:
        raise ValueError(f"'{name}' matches more than one of your accounts")
    return hits[0] if hits else None


def require_platform(db, platform_id: int):
    from backend.models import Platform

    return _load(db, Platform, platform_id, "Platform", lambda d, r: r.owner_user_id)


def require_holding(db, holding_id: int):
    from backend.models import Holding, Platform

    return _load(db, Holding, holding_id, "Holding", lambda d, r: d.get(Platform, r.platform_id).owner_user_id)


def require_portfolio_event(db, event_id: int):
    from backend.models import Platform, PortfolioEvent

    return _load(db, PortfolioEvent, event_id, "Portfolio event",
                 lambda d, r: d.get(Platform, r.platform_id).owner_user_id)


def require_closed_position(db, position_id: int):
    from backend.models import ClosedPosition

    return _load(db, ClosedPosition, position_id, "Closed position", lambda d, r: r.owner_user_id)


def require_thread(db, thread_id):
    from backend.models import Thread

    return _load(db, Thread, thread_id, "Thread", lambda d, r: r.user_id)


def require_attachment(db, attachment_id):
    from backend.models import Attachment, Thread

    return _load(db, Attachment, attachment_id, "Attachment", lambda d, r: d.get(Thread, r.thread_id).user_id)


def proposal_scope_ids(db, operation: str, payload: dict) -> list[int]:
    try:
        return _proposal_scope_ids(db, operation, payload)
    except (KeyError, TypeError):  # a payload that doesn't name its accounts is creator-only
        return []


def _proposal_scope_ids(db, operation: str, payload: dict) -> list[int]:
    """Sorted distinct ids of the accounts a proposal touches, resolved as the acting user (D-03).

    [] means creator-only: every other operation, a name or record the user can't resolve, a record
    that is a portfolio-event leg, or a transfer pair whose other leg the user can't see."""
    from backend.models import PortfolioEvent, Transaction

    rows = payload.get("rows") or []
    visible = set(db.scalars(visible_account_ids()))
    found: set[int] = set()
    if operation in ("add_transaction", "add_transfer"):
        for r in rows:
            after = r["after"]
            for name in ([after["account"]] if operation == "add_transaction"
                         else [after["leg_a"]["account"], after["leg_b"]["account"]]):
                acct = resolve_writable_account(db, name)  # ambiguity raises, an unknown name is creator-only
                if acct is None:
                    return []
                found.add(acct.id)
    elif operation in ("edit_transaction", "delete_transaction"):
        for r in rows:
            try:
                tx = require_transaction(db, r["id"])
            except NotFound:
                return []
            if db.query(PortfolioEvent.id).filter(PortfolioEvent.transaction_id == tx.id).first():
                return []
            legs = [tx]
            if operation == "delete_transaction" and tx.transfer_pair_id is not None:
                legs = db.query(Transaction).filter(Transaction.transfer_pair_id == tx.transfer_pair_id).all()
            if any(leg.account_id not in visible for leg in legs):
                return []
            found.update(leg.account_id for leg in legs)
    elif operation == "add_balance_adjustment":
        for r in rows:
            if r["account_id"] not in visible:
                return []
            found.add(r["account_id"])
    return sorted(found)


def proposal_audience() -> sa.ColumnElement:
    """The creator, or a viewer who can see every account of a non-empty scope_account_ids (D-04).

    cardinality > 0 matters: with no element to fail NOT EXISTS, an empty scope would admit everyone."""
    from backend.models import Proposal

    ids = sa.func.unnest(Proposal.scope_account_ids).table_valued("sid").render_derived()  # AS anon(sid)
    hidden = sa.select(sa.literal(1)).select_from(ids).where(ids.c.sid.not_in(visible_account_ids()))
    return sa.or_(
        Proposal.created_by_user_id == current_user_id(),
        sa.and_(sa.func.cardinality(Proposal.scope_account_ids) > 0, ~hidden.exists()),
    )


def require_proposal(db, proposal_id, *, lock: bool = False):
    """A proposal in the caller's audience, or NotFound exactly like a missing id (D-05).
    With lock the row is held FOR UPDATE first, so the audience check sees membership as of the lock."""
    from backend.models import Proposal

    current_user_id()
    row = db.get(Proposal, proposal_id, with_for_update=lock)
    if row is None or db.execute(sa.select(1).where(Proposal.id == proposal_id, proposal_audience())).first() is None:
        raise NotFound(f"Proposal {proposal_id} not found")
    return row
