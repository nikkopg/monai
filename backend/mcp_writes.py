"""Curated MCP write wrappers (Phase 32) plus the duplicate-flag helper.

The wrappers fix channel "mcp" themselves and are registered on FastMCP only,
never in tools.TOOLS (D-02, D-03). propose_batch is shared with the upload
channel (Phase 39, D-20). Every refusal is a fixed-text ToolError and
no token, code or key is ever returned or logged (D-21). backend.main imports
this module's helper, so anything from backend.main is imported lazily inside
functions.
"""
import functools
import hmac
import logging
import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import NoReturn
from zoneinfo import ZoneInfo

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend import scope
from backend.db import get_session_sync
from backend.models import AuditLog, Holding, Platform, PortfolioEvent, Proposal, Transaction
from backend.proposals import ALL_SKIPPED_MSG, transition
from backend.schemas import TradeRow
from backend.tools import _make_proposal, _tx_before, merchant_mask

logger = logging.getLogger(__name__)

CAPTURE_OPS = ("add_transaction", "add_transfer", "add_trades")
MCP_OPS = (*CAPTURE_OPS, "edit_transaction")  # what an MCP client may replace or reject
MAX_BATCH_ROWS = 500
MAX_TRADE_ROWS = 200  # each applied trade replays its whole position
MAX_ATTEMPTS = 5
HOURLY_CAP = 20  # failed MCP code attempts per clock hour, all proposals (D-12)
_CAP_LOCK_KEY = 7301932  # advisory xact lock id serializing the cap check
NEXT_STEP = "Ask the owner for the 6-character code shown in monai, then call confirm_proposal. Never guess a code."
_GENERIC = "Could not complete this request. Nothing was changed."
_MERCHANT_MAX = 512
_JAKARTA = ZoneInfo("Asia/Jakarta")
_MAX_FLAGS = 5
_FLAG_WINDOW_DAYS = 3
_MIN_DAY = date(1970, 1, 1)  # propose floor; also keeps flag-window arithmetic off date.min


def _clean_text(value: str | None, limit: int | None = 80) -> str | None:
    """Strip control/format characters and cap length (ledger text flows to an LLM)."""
    if value is None:
        return None
    # Line breaks and tabs become a space so "a\nb" stays two words; other
    # control/format characters (incl. bidi overrides) are dropped.
    kept = "".join(
        " " if c in "\t\n\r\u2028\u2029" else c
        for c in value
        if c in "\t\n\r\u2028\u2029" or unicodedata.category(c)[0] != "C"
    )
    return kept.strip()[:limit]


def _merchant_key(merchant: str | None) -> str:
    """Normalize a merchant so "ZZ SHOP 1234" and "zz shop" share one history bucket.

    Casefold, collapse whitespace, drop trailing reference-code tokens (a digit and
    not led by 3+ letters; the first token is never dropped), then strip trailing
    digits/punctuation. A non-empty merchant never gives an empty key:
    "ZZ SHOP #A12B" -> "zz shop"; "1234" -> "1234".
    """
    toks = (merchant or "").casefold().split()
    collapsed = " ".join(toks)
    while len(toks) > 1 and re.search(r"\d", toks[-1]) and not re.match(r"[^\W\d_]{3}", toks[-1]):
        toks.pop()
    return re.sub(r"[\d#*/:._-]+$", "", " ".join(toks)).rstrip() or collapsed


def _history_categories(db: Session, currency: str) -> dict[str, str]:
    """Normalized merchant key -> the owner's most-used category name for it, in `currency` only.

    Most used wins, ties go to the most recent date, then the highest id. Transfers,
    balance adjustments and system categories (Transfer, Uncategorized) are ignored.
    The joined categories.name is the current canonical name, so it is always one of
    the owner's existing categories.
    """
    # ponytail: full-history GROUP BY once per upload batch; ceiling is ledger size,
    # upgrade path is a stored merchant-key column with an index.
    rows = db.execute(text(
        "SELECT t.merchant, c.name, COUNT(*), MAX(t.date), MAX(t.id) FROM transactions t "
        "JOIN categories c ON c.id = t.category_id "
        "WHERE NOT t.is_transfer AND t.merchant IS NOT NULL AND COALESCE(t.category, '') <> 'Adjustment' "
        "AND NOT c.is_system AND t.currency = :currency "
        f"AND t.account_id IN {scope.VISIBLE_ACCOUNT_IDS} GROUP BY t.merchant, c.name"),
        scope.uid_params({"currency": currency}))
    best: dict[tuple[str, str], tuple] = {}
    for merchant, name, n, last, last_id in rows:
        key = (_merchant_key(merchant), name)
        if not key[0]:
            continue
        old = best.get(key, (0, last, last_id))
        best[key] = (old[0] + n, max(old[1], last), max(old[2], last_id))
    winner: dict[str, tuple] = {}
    for (key, name), score in best.items():
        if key not in winner or score > winner[key][0]:
            winner[key] = (score, name)
    return {key: name for key, (_, name) in winner.items()}


def _entries(p: Proposal, ids: dict[str, int]):
    """Yield (row_index, account_id, amount, day, skipped) per matchable payload entry.

    A transfer row yields both legs. Any missing or unparseable field drops that
    entry (chat payloads may hold None dates or odd names).
    """
    for i, row in enumerate((p.payload or {}).get("rows") or []):
        try:
            after = row["after"]
            if p.operation == "add_transfer":
                legs = [after["leg_a"], after["leg_b"]]
            elif p.operation == "add_trades":  # matched on its cash leg, which outlives a closed position
                cash = Decimal(str(after["cash_amount"]))
                legs = [{"account": after["source_account_name"], "date": after["date"],
                         "amount": -cash if after["side"] == "buy" else cash}]
            else:
                legs = [after]
        except (KeyError, TypeError, InvalidOperation):
            continue
        for leg in legs:
            try:
                amount = Decimal(str(leg["amount"]))
                day = date.fromisoformat(str(leg["date"])[:10])
                # Chat stores dates unvalidated; an extreme one would overflow the window (WR-01).
                if not amount.is_finite() or not _MIN_DAY <= day <= date(9000, 1, 1):
                    continue
                yield (i, ids[leg["account"]], amount, day, bool(row.get("skip")))
            except (KeyError, TypeError, ValueError, InvalidOperation):
                continue


def duplicate_flags(db: Session, proposals: list[Proposal]) -> dict[uuid.UUID, list[list[dict]]]:
    """Advisory duplicate flags, one list per payload row (D-17, D-18).

    A row is flagged when another row has the same account id, the same exact
    amount and a date within 3 days: in the ledger (transfer legs included),
    in any other pending unexpired capture proposal, or elsewhere in its own
    batch. Skipped rows are not match targets but keep their own flags. Flags
    never block. Three queries total; both sides are Jakarta wall-clock days.
    """
    # A name held by two visible accounts maps to nothing: no flag beats a flag on the wrong account.
    names: dict[str, list[int]] = {}
    for name, i in db.execute(
        text(f"SELECT a.name, a.id FROM accounts a WHERE a.id IN {scope.VISIBLE_ACCOUNT_IDS}"), scope.uid_params()
    ):
        names.setdefault(name, []).append(i)
    ids = {name: hits[0] for name, hits in names.items() if len(hits) == 1}
    targets = (
        db.query(Proposal)
        .filter(Proposal.status == "pending", Proposal.expires_at > func.now(),
                Proposal.operation.in_(CAPTURE_OPS), Proposal.created_by_user_id == scope.current_user_id())
        .order_by(Proposal.created_at, Proposal.id)
        .all()
    )
    by_key: dict[tuple, list[tuple]] = {}
    for t in targets:
        for j, acc, amt, day, skipped in _entries(t, ids):
            if not skipped:
                by_key.setdefault((acc, amt), []).append((t.id, j, day))

    subjects = {
        p.id: list(_entries(p, ids)) for p in proposals if p.operation in CAPTURE_OPS
    }
    flat = [e for es in subjects.values() for e in es]
    ledger: dict[tuple, list] = {}
    if flat:
        days = [e[3] for e in flat]
        lo = datetime.combine(min(days) - timedelta(days=_FLAG_WINDOW_DAYS), datetime.min.time())
        hi = datetime.combine(max(days) + timedelta(days=_FLAG_WINDOW_DAYS + 1), datetime.min.time())
        rows = db.execute(
            text(
                "SELECT id, date, amount, " + merchant_mask("transactions") + " AS merchant, account_id FROM transactions "
                "WHERE account_id = ANY(:ids) AND amount = ANY(:amts) "
                "AND date >= :lo AND date < :hi ORDER BY date, id"
            ),
            {"ids": list({e[1] for e in flat}), "amts": list({e[2] for e in flat}), "lo": lo, "hi": hi,
             **scope.uid_params()},
        ).all()
        for r in rows:
            ledger.setdefault((r.account_id, r.amount), []).append(r)

    out: dict[uuid.UUID, list[list[dict]]] = {}
    for p in proposals:
        if p.operation not in CAPTURE_OPS:
            continue
        flags: list[list[dict]] = [[] for _ in (p.payload or {}).get("rows") or []]
        for j, acc, amt, day, _skipped in subjects[p.id]:
            row_flags = flags[j]
            for tx in ledger.get((acc, amt), []):
                if abs((tx.date.date() - day).days) <= _FLAG_WINDOW_DAYS:
                    row_flags.append({
                        "kind": "transaction", "id": tx.id, "date": tx.date.date().isoformat(),
                        "amount": str(tx.amount), "merchant": _clean_text(tx.merchant),
                    })
            for pid, k, tday in by_key.get((acc, amt), []):
                if (pid, k) != (p.id, j) and abs((tday - day).days) <= _FLAG_WINDOW_DAYS:
                    row_flags.append({"kind": "proposal", "id": str(pid), "row": k})
        # De-duplicate (two transfer legs can hit the same target); ledger flags come first.
        for j, row_flags in enumerate(flags):
            seen, uniq = set(), []
            for f in sorted(row_flags, key=lambda f: f["kind"] != "transaction"):
                key = (f["kind"], f["id"], f.get("row"))
                if key not in seen:
                    seen.add(key)
                    uniq.append(f)
            flags[j] = uniq[:_MAX_FLAGS]
        out[p.id] = flags
    return out


# ---------------------------------------------------------------------------
# Fixed-message contract (D-21)
# ---------------------------------------------------------------------------

def _refuse(msg: str) -> NoReturn:
    """Refusals are ToolErrors so clients see isError true (A5)."""
    raise ToolError(msg, log_level=logging.INFO)


def _safe(fn):
    """ToolErrors pass through; anything else becomes one fixed text.

    Only the exception type name is logged: exception text can carry SQL
    parameters, which must never reach MCP output or logs.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            logger.error("mcp write tool %s failed: %s", fn.__name__, type(e).__name__)
            raise ToolError(_GENERIC, log_level=logging.INFO) from None

    return wrapper


class BatchRefused(ValueError):
    """Fixed-text refusal from propose_batch; the MCP wrapper re-raises it as a ToolError."""


class TxnRow(BaseModel):
    """One proposed transaction row; no currency or is_transfer (D-04)."""

    model_config = ConfigDict(extra="forbid")

    date: str = Field(description="YYYY-MM-DD, not in the future")
    amount: str | int | float = Field(description="Signed: negative = expense, positive = income")
    account: str = Field(description="Existing liquid account name (see find_accounts)")
    merchant: str | None = None
    category: str | None = None
    notes: str | None = None


class UploadRow(TxnRow):
    """Upload-channel row (parser output). Internal: never registered on FastMCP,
    so TxnRow's published schema is unchanged."""

    raw_line: str | None = None
    llm_read: bool = False
    assumptions: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Validation (D-05); no message echoes a submitted value
# ---------------------------------------------------------------------------

def _parse_day(value) -> date | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_amount(value) -> Decimal | None:
    """Finite, below 10**16, at most 2 decimals; returned quantized. Zero is the caller's call."""
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    if not d.is_finite() or abs(d) >= Decimal(10) ** 16:
        return None
    q = d.quantize(Decimal("0.01"))
    return q if q == d else None


def _load_refs(db: Session):
    """(liquid accounts by casefolded name, casefolded -> canonical category)."""
    accounts: dict[str, list] = {}
    for id_, name, currency in db.execute(
        text(f"SELECT id, name, currency FROM accounts WHERE type = 'liquid' AND id IN {scope.VISIBLE_ACCOUNT_IDS}"),
        scope.uid_params(),
    ):
        accounts.setdefault(name.strip().casefold(), []).append((id_, name, currency))
    cats: dict[str, str] = {}
    for (name,) in db.execute(text("SELECT name FROM categories ORDER BY id")):
        cats.setdefault(name.strip().casefold(), name)  # lowest id wins a case-insensitive tie
    return accounts, cats


def _resolve_account(accounts, name):
    hits = accounts.get(name.strip().casefold(), []) if isinstance(name, str) else []
    if not hits:
        return None, "unknown account, call find_accounts"
    if len(hits) > 1:
        return None, "account name matches more than one account, call find_accounts"
    return hits[0], None


def _date_error(value, today: date) -> str | None:
    day = _parse_day(value)
    if day is None:
        return "date must be YYYY-MM-DD"
    if day < _MIN_DAY:
        return "date is too far in the past"
    return "date is in the future" if day > today else None


def _text_error(label: str, value, limit: int | None = None) -> str | None:
    if value is None:
        return None
    if "\x00" in value:  # Postgres text and JSONB cannot hold NUL
        return f"{label} contains an invalid character"
    if limit and len(value) > limit:
        return f"{label} is longer than {limit} characters"
    return None


# ---------------------------------------------------------------------------
# Propose, reject, replace
# ---------------------------------------------------------------------------

def _supersede(db: Session, replaces: str) -> uuid.UUID:
    """Supersede the caller's own pending, unlocked capture proposal (D-14).

    Same session as the insert of its replacement, so any later failure rolls
    both back. Cross-operation replace is allowed.
    """
    from fastapi import HTTPException

    from backend.main import _require_pending

    try:
        pid = uuid.UUID(str(replaces))
    except ValueError:
        _refuse("No proposal with that id.")
    try:
        old = scope.require_proposal(db, pid, lock=True)
    except scope.NotFound:  # outside the audience reads like a random uuid
        _refuse("No proposal with that id.")
    if old.channel != "mcp":
        _refuse("Only proposals created over MCP can be replaced; change this one in monai.")
    if old.operation not in MCP_OPS:
        _refuse("Only transaction, transfer, trade and edit proposals can be replaced.")
    try:
        _require_pending(old)
    except HTTPException as e:
        if e.status_code == 410:
            _refuse("That proposal expired; propose again without replaces.")
        _refuse(f"That proposal is already {old.status}; propose again without replaces.")
    if old.failed_attempts >= MAX_ATTEMPTS:
        _refuse("That proposal is locked after 5 wrong codes and cannot be replaced; "
                "the owner can approve or reject it in monai.")
    transition(old, "superseded")
    db.flush()
    return old.id


def _supersede_upload(db: Session, attachment_id: str) -> uuid.UUID | None:
    """Supersede this attachment's pending upload proposals (D-20); returns the newest id.

    Same session as the replacement's insert, so a later failure rolls both back.
    """
    rows = db.execute(text(
        "SELECT id FROM proposals WHERE channel = 'upload' AND status = 'pending' "
        "AND created_by_user_id = :uid AND payload->'attachment'->>'id' = :aid "
        "ORDER BY created_at DESC FOR UPDATE"),
        scope.uid_params({"aid": attachment_id})).scalars().all()
    for pid in rows:
        transition(db.get(Proposal, pid), "superseded")
    db.flush()
    return rows[0] if rows else None


def _create(db: Session, operation: str, payload: dict, replaces: str | None, summary: str, many: bool,
            *, channel: str = "mcp") -> dict:
    """Insert one proposal (mcp by default; superseding `replaces`) and commit once.

    The token _make_proposal returns is discarded; flags are computed after the
    supersede flush so a replacement is not flagged against its predecessor.
    """
    upload = channel == "upload"
    old_id = _supersede_upload(db, payload["attachment"]["id"]) if upload else _supersede(db, replaces) if replaces else None
    pid, _ = _make_proposal(operation, payload, channel, db=db, supersedes_id=old_id)
    p = scope.require_proposal(db, uuid.UUID(pid))
    flags = duplicate_flags(db, [p]).get(p.id, [])  # an edit has none
    dups = [{"row": i, "matches": f} for i, f in enumerate(flags) if f]
    if dups:
        summary += f", {len(dups)} flagged as possible duplicate(s)" if many else ", flagged as a possible duplicate"
    if operation == "add_trades" and dups:  # stored too: the chat card has no computed flags
        marked = {d["row"] for d in dups}
        p.payload = {**p.payload, "rows": [{**r, "possible_duplicate": True} if i in marked else r
                                           for i, r in enumerate(p.payload["rows"])]}
    if upload:
        # Rows a person should look at: possible duplicate, LLM-read, or a parser assumption.
        flagged = sum(1 for i, row in enumerate(payload["rows"])
                      if flags[i] or row["after"]["llm_read"] or row["after"]["assumptions"])
        p.payload = {**p.payload, "attachment": {**p.payload["attachment"], "flagged_count": flagged}}
    result = {
        "proposal_id": str(p.id),
        "summary": summary,
        "row_count": len(payload["rows"]),
        "expires_at": p.expires_at.isoformat(),
        "duplicates": dups,
    }
    if channel == "mcp":
        result["next_step"] = NEXT_STEP
    elif upload:
        result["flagged"] = flagged
    db.commit()
    return result


def propose_batch(
    db: Session,
    rows: list[TxnRow],
    *,
    channel: str,
    replaces: str | None = None,
    account: tuple[int, str, str] | None = None,
    provenance: dict | None = None,
    attachment: dict | None = None,
) -> dict:
    """Validate a batch of transaction rows and create one proposal (D-20).

    Shared by the MCP tool (channel "mcp") and the upload channel. Raises
    BatchRefused with a fixed text; the caller commits nothing on refusal.
    """
    if not rows:
        raise BatchRefused("Send at least one row.")
    if len(rows) > MAX_BATCH_ROWS:
        raise BatchRefused(f"Too many rows ({len(rows)}). Send at most {MAX_BATCH_ROWS} rows per call; "
                           "split the batch into several calls.")
    today = datetime.now(_JAKARTA).date()
    errors: list[str] = []
    out: list[dict] = []
    names: set[str] = set()
    upload = channel == "upload"
    accounts, cats = _load_refs(db)
    if upload:
        if account is None or attachment is None:
            raise ValueError("upload batches need an account and an attachment")
        # Row text never picks the account (D-13): re-check the passed id as liquid now.
        row = db.execute(
            text(f"SELECT id, name, currency FROM accounts WHERE id = :id AND type = 'liquid' "
                 f"AND id IN {scope.VISIBLE_ACCOUNT_IDS}"),
            scope.uid_params({"id": account[0]})).first()
        if row is None:
            raise BatchRefused("The account for this file can't take transactions any more. "
                               "Upload it again with another account.")
        account = (row[0], row[1], row[2])
    for i, r in enumerate(rows):
        errs = []
        acct, err = (account, None) if upload else _resolve_account(accounts, r.account)
        if err:
            errs.append(err)
        category = None
        if r.category:
            category = cats.get(r.category.strip().casefold())
            if category is None and not upload:  # an upload row keeps its text in notes, not a bad category
                errs.append("unknown category, call list_categories")
        amount = _parse_amount(r.amount)
        if amount is None or amount == 0:
            errs.append("amount must be a non-zero number with at most 2 decimals")
        errs += [e for e in (_date_error(r.date, today),
                             _text_error("merchant", r.merchant, _MERCHANT_MAX),
                             _text_error("notes", r.notes)) if e]
        if errs:
            errors += [f"row {i}: {e}" for e in errs]
            continue
        names.add(acct[1])
        after = {
            "date": r.date, "amount": str(amount), "account": acct[1], "category": category,
            # External-LLM text enters the ledger here: strip control/bidi chars (WR-03).
            "merchant": _clean_text(r.merchant, None), "notes": _clean_text(r.notes, None),
            "currency": acct[2], "is_transfer": False,
        }
        if upload:
            after |= {**(provenance or {}), "llm_read": r.llm_read, "raw_line": _clean_text(r.raw_line, 200),
                      "assumptions": list(r.assumptions)}
        out.append({"before": None, "after": after})
    if errors:
        more = f", and {len(errors) - 20} more" if len(errors) > 20 else ""
        raise BatchRefused("Nothing was proposed. Fix these rows (numbered from 0) and call again: "
                           + "; ".join(errors[:20]) + more)
    if upload and any(o["after"]["category"] is None for o in out):
        # Fill from the owner's own history; row level (not in `after`, which goes to AuditLog).
        history = {c: _history_categories(db, c) for c in {o["after"]["currency"] for o in out}}
        for o in out:
            suggested = (history[o["after"]["currency"]].get(_merchant_key(o["after"]["merchant"]))
                         if o["after"]["category"] is None else None)
            if suggested:
                o["after"]["category"] = suggested
                o["category_suggested"] = True
    n = len(out)
    payload = {"operation": "add_transaction", "rows": out}
    if upload:
        payload["attachment"] = {**attachment, "row_count": n}
    return _create(db, "add_transaction", payload, replaces,
                   f"Add {n} transaction(s) to {', '.join(sorted(names))}", many=True, channel=channel)


# ---------------------------------------------------------------------------
# Trade batches (buys and sells from a platform's history)
# ---------------------------------------------------------------------------

def _parse_units(value, places: str) -> Decimal | None:
    """A positive finite number rounded to the stored scale, or None (also when it rounds to 0)."""
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    if not d.is_finite() or not 0 < d < Decimal(10) ** 15:
        return None
    return d.quantize(Decimal(places), rounding=ROUND_HALF_UP) or None


class _Position:
    """One (ticker, platform) position while a batch is replayed in the order it would be applied."""

    def __init__(self, db: Session, ticker: str, platform_id: int, first_day: date):
        scope.require_platform(db, platform_id)
        holding = db.query(Holding).filter(
            Holding.ticker == ticker, Holding.platform_id == platform_id).one_or_none()
        events = db.query(PortfolioEvent).filter(
            PortfolioEvent.ticker == ticker, PortfolioEvent.platform_id == platform_id
        ).order_by(PortfolioEvent.date, PortfolioEvent.id).all()
        sign = {"buy": 1, "deposit": 1, "sell": -1}
        self.moves = [(e.date, sign.get(e.event_type, 0) * e.quantity) for e in events]
        if not events and holding is not None:  # writes._check_position_target opens it with one lot
            self.moves = [(first_day, holding.quantity)]
        self.currency = holding.currency if holding is not None else None
        self.before = holding.quantity if holding is not None else Decimal(0)

    def apply(self, day: date, qty: Decimal) -> bool:
        """Add one move; False when a sell leaves the ledger negative at or after it (writes._refuse_oversell)."""
        at = sum(1 for d, _ in self.moves if d <= day)
        self.moves.insert(at, (day, qty))
        if qty > 0:
            return True
        running = sum((q for _, q in self.moves[:at]), Decimal(0))
        for _, q in self.moves[at:]:
            running += q
            if running < 0:
                return False
        return True


def _trade_after(r: TradeRow, accounts, platforms, tickers, today: date) -> tuple[dict, list[str]]:
    """(payload `after`, errors) for one row; the price currency is filled in during the replay."""
    acct, err = _resolve_account(accounts, r.account)
    errs = [err] if err else []
    hits = platforms.get(r.platform.strip().casefold(), [])
    if len(hits) != 1:
        errs.append("platform name matches more than one platform" if hits else "unknown platform, call find_platforms")
    ticker = _clean_text(r.ticker, None)
    if not ticker or len(ticker) > 32:
        errs.append("ticker must be 1 to 32 characters")
    numbers = {k: _parse_units(getattr(r, k), places)
               for k, places in (("quantity", "1e-8"), ("price", "1e-12"), ("cash_amount", "0.01"))}
    errs += [f"{k} must be a positive number" for k, v in numbers.items() if v is None]
    fee = None
    if r.fee is not None and str(r.fee).strip() not in ("", "0", "0.0"):
        fee = _parse_units(r.fee, "1e-8")
        if fee is None or r.fee_kind is None:
            errs.append("fee must be a positive number with fee_kind coin or cash")
        elif r.side == "buy" and r.fee_kind == "coin" and numbers["quantity"] and fee >= numbers["quantity"]:
            errs.append("a coin fee must be smaller than the quantity bought")
    currency = (r.price_currency or "").strip().upper() or None
    if currency and not re.fullmatch(r"[A-Z]{3,4}", currency):
        errs.append("price_currency must be a 3 or 4 letter code")
    errs += [e for e in (_date_error(r.date, today), _text_error("notes", r.notes)) if e]
    if errs:
        return {}, errs
    platform_id, platform = hits[0]
    return {
        "side": r.side, "date": r.date, "platform": platform, "platform_id": platform_id,
        # The spelling already held (or first used in this batch) wins: "abc" and "ABC" are one position.
        "ticker": tickers.setdefault((platform_id, ticker.casefold()), ticker),
        "quantity": format(numbers["quantity"], "f"), "price": format(numbers["price"].normalize(), "f"),
        "event_currency": currency,
        "source_account_name": acct[1], "cash_currency": acct[2],
        "cash_amount": float(numbers["cash_amount"]),  # the funded primitives take a number; JSON has no Decimal
        "asset_type": r.asset_type,
        "fee": format(fee, "f") if fee else None, "fee_kind": r.fee_kind if fee else None,
        "notes": _clean_text(r.notes, None),
    }, []


def propose_trade_batch(db: Session, rows: list, *, channel: str, replaces: str | None = None) -> dict:
    """Validate a batch of buys and sells and create one add_trades proposal.

    Shared by the MCP tool and the chat tool. Rows are stored oldest first, the order they
    are applied in. Each position is replayed on top of its ledger, so a sell of more than
    was held is refused here, naming its row, instead of failing the approval. Raises
    BatchRefused with a fixed text.
    """
    if not rows:
        raise BatchRefused("Send at least one trade.")
    if len(rows) > MAX_TRADE_ROWS:
        raise BatchRefused(f"Too many trades ({len(rows)}). Send at most {MAX_TRADE_ROWS} per call, oldest first, "
                           "and have each batch approved before sending the next.")
    today = datetime.now(_JAKARTA).date()
    accounts, _ = _load_refs(db)
    platforms: dict[str, list] = {}
    for pid, name in db.query(Platform.id, Platform.name).filter(Platform.id.in_(scope.owned_platform_ids())):
        platforms.setdefault(name.strip().casefold(), []).append((pid, name))
    tickers = {
        (pid, t.casefold()): t
        for model in (PortfolioEvent, Holding)  # the holding's spelling wins
        for pid, t in db.query(model.platform_id, model.ticker).filter(model.platform_id.in_(scope.owned_platform_ids()))
    }
    errors: list[str] = []
    parsed: list[tuple[int, dict]] = []
    for i, r in enumerate(rows):
        try:
            row = r if isinstance(r, TradeRow) else TradeRow.model_validate(r)
        except ValidationError as e:  # chat passes plain dicts; name the fields, never the values
            fields = sorted({str(x["loc"][0]) for x in e.errors() if x["loc"]})
            errors.append(f"row {i}: missing, unknown or invalid field(s): {', '.join(fields)[:200] or 'row'}")
            continue
        after, errs = _trade_after(row, accounts, platforms, tickers, today)
        errors += [f"row {i}: {e}" for e in errs]
        if not errs:
            parsed.append((i, after))

    positions: dict[tuple, _Position] = {}
    if not errors:
        if parsed[0][1]["date"] > parsed[-1][1]["date"]:
            parsed.reverse()  # a newest-first export: keeps same-day trades in the order they happened
        parsed.sort(key=lambda x: x[1]["date"])
        for i, a in parsed:
            key, day = (a["platform"], a["ticker"]), date.fromisoformat(a["date"])
            if key not in positions:
                positions[key] = _Position(db, a["ticker"], a["platform_id"], day)
            pos = positions[key]
            a["event_currency"] = a["event_currency"] or pos.currency or a["cash_currency"]
            pos.currency = pos.currency or a["event_currency"]
            if a["event_currency"] != pos.currency:
                errors.append(f"row {i}: price_currency differs from the position's other trades "
                              "(one currency per position)")
                continue
            qty, coin = Decimal(a["quantity"]), Decimal(a["fee"]) if a["fee_kind"] == "coin" else Decimal(0)
            if not pos.apply(day, qty - coin if a["side"] == "buy" else -(qty + coin)):
                errors.append(f"row {i}: sells more than was held at that point; an earlier buy may be missing, "
                              "or this trade is already recorded")
                break  # every later row of this position would fail for the same reason
    if errors:
        more = f", and {len(errors) - 20} more" if len(errors) > 20 else ""
        raise BatchRefused("Nothing was proposed. Fix these rows (numbered from 0, as sent) and call again: "
                           + "; ".join(errors[:20]) + more)

    held = [{"platform": plat, "ticker": t, "before": _units(p.before),
             "after": _units(sum((q for _, q in p.moves), Decimal(0)))} for (plat, t), p in positions.items()]
    buys = sum(1 for _, a in parsed if a["side"] == "buy")
    payload = {"operation": "add_trades", "rows": [{"before": None, "after": a} for _, a in parsed],
               "positions": held}
    plats = ", ".join(sorted({a["platform"] for _, a in parsed}))
    result = _create(db, "add_trades", payload, replaces,
                     f"Record {buys} buy(s) and {len(parsed) - buys} sell(s) on {plats}", many=True, channel=channel)
    result["positions"] = held
    result["note"] = ("Rows are now sorted oldest first; duplicates are numbered in that order. Tell the owner about "
                      "every position whose 'before' is not 0: if that holding already includes these trades, "
                      "approving would count them twice.")
    return result


def _units(q: Decimal) -> str:
    return format(q.normalize(), "f") if q else "0"


@_safe
def propose_trades(rows: list[TradeRow], replaces: str | None = None) -> dict:
    with get_session_sync() as db:
        try:
            return propose_trade_batch(db, rows, channel="mcp", replaces=replaces)
        except BatchRefused as e:
            _refuse(str(e))


class TxnEdit(BaseModel):
    """One edit of a recorded transaction; a field left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    id: int = Field(description="Transaction id from search_ledger or find_transactions")
    category: str | None = None
    merchant: str | None = None
    amount: str | int | float | None = Field(default=None, description="Signed: negative = expense, positive = income")
    date: str | None = Field(default=None, description="YYYY-MM-DD, not in the future")
    account: str | None = Field(default=None, description="Move to this existing liquid account of the same currency")
    notes: str | None = None


def _edit_after(db: Session, r: TxnEdit, accounts, cats, today: date) -> tuple[dict, dict, list[str]]:
    """(before, after, errors); `after` holds only the changed fields, so a late approval can't undo a newer edit."""
    try:
        tx = scope.require_transaction(db, r.id)
    except scope.NotFound:
        return {}, {}, ["no transaction with that id"]
    if (tx.is_transfer or tx.transfer_pair_id is not None
            or db.query(PortfolioEvent.id).filter(PortfolioEvent.transaction_id == tx.id).first()):
        return {}, {}, ["part of a transfer, trade, coupon or balance adjustment; the owner can change it in monai"]
    errs: list[str] = []
    after: dict = {}
    if r.category is not None:
        after["category"] = cats.get(r.category.strip().casefold())
        if after["category"] is None:
            errs.append("unknown category, call list_categories")
    if r.amount is not None:
        amount = _parse_amount(r.amount)
        if not amount:
            errs.append("amount must be a non-zero number with at most 2 decimals")
        after["amount"] = str(amount)
    if r.date is not None:
        errs += [e for e in (_date_error(r.date, today),) if e]
        after["date"] = r.date
    if r.account is not None:
        acct, err = _resolve_account(accounts, r.account)
        if err:
            errs.append(err)
        elif acct[2] != tx.currency:
            errs.append("that account has another currency")
        elif tx.account.owner_user_id != scope.current_user_id():
            errs.append("only the account's owner can move its transactions")
        else:
            after["account"] = acct[1]
    for field, limit in (("merchant", _MERCHANT_MAX), ("notes", None)):
        value = getattr(r, field)
        if value is not None:
            errs += [e for e in (_text_error(field, value, limit),) if e]
            after[field] = _clean_text(value, None)
    if not after and not errs:
        errs.append("nothing to change")
    return {**_tx_before(db, tx), "account": tx.account.name}, after, errs


@_safe
def propose_transaction_edits(rows: list[TxnEdit], replaces: str | None = None) -> dict:
    if not rows or len(rows) > MAX_TRADE_ROWS:
        _refuse(f"Send 1 to {MAX_TRADE_ROWS} edits per call.")
    if len({r.id for r in rows}) != len(rows):
        _refuse("Nothing was proposed. Each transaction id may appear only once.")
    today = datetime.now(_JAKARTA).date()
    errors, out = [], []
    with get_session_sync() as db:
        accounts, cats = _load_refs(db)
        for i, r in enumerate(rows):
            before, after, errs = _edit_after(db, r, accounts, cats, today)
            errors += [f"row {i}: {e}" for e in errs]
            out.append({"id": r.id, "before": before, "after": after})
        if errors:
            more = f", and {len(errors) - 20} more" if len(errors) > 20 else ""
            _refuse("Nothing was proposed. Fix these rows (numbered from 0) and call again: "
                    + "; ".join(errors[:20]) + more)
        result = _create(db, "edit_transaction", {"operation": "edit_transaction", "rows": out}, replaces,
                         f"Edit {len(out)} transaction(s)", many=True)
    return {**result, "changes": [{"id": o["id"], "before": {k: o["before"][k] for k in o["after"]},
                                   "after": o["after"]} for o in out]}


@_safe
def propose_transactions(rows: list[TxnRow], replaces: str | None = None) -> dict:
    with get_session_sync() as db:
        try:
            return propose_batch(db, rows, channel="mcp", replaces=replaces)
        except BatchRefused as e:
            _refuse(str(e))


@_safe
def propose_transfer(
    from_account: str,
    to_account: str,
    amount: str | int | float,
    date: str,
    notes: str | None = None,
    to_amount: str | int | float | None = None,
    replaces: str | None = None,
) -> dict:
    today = datetime.now(_JAKARTA).date()
    errors: list[str] = []
    with get_session_sync() as db:
        accounts, _ = _load_refs(db)
        src, err = _resolve_account(accounts, from_account)
        if err:
            errors.append(f"from_account: {err}")
        dst, err = _resolve_account(accounts, to_account)
        if err:
            errors.append(f"to_account: {err}")
        if src and dst and src[0] == dst[0]:
            errors.append("from_account and to_account must be different accounts")
        mag = _parse_amount(amount)
        if mag is None or mag <= 0:
            errors.append("amount must be a positive number with at most 2 decimals")
        to_mag = None if to_amount is None else _parse_amount(to_amount)
        if to_amount is not None and (to_mag is None or to_mag <= 0):
            errors.append("to_amount must be a positive number with at most 2 decimals")
        elif src and dst and src[0] != dst[0]:
            cross = src[2] != dst[2]
            if cross and to_amount is None:
                errors.append(f"Transfers between {src[2]} and {dst[2]} accounts need both amounts: "
                              "pass to_amount, the amount received")
            elif not cross and to_mag is not None and to_mag != mag:
                errors.append("A transfer between two accounts in the same currency moves one amount; "
                              "record a fee as a separate expense")
        errors += [e for e in (_date_error(date, today), _text_error("notes", notes)) if e]
        if errors:
            _refuse("Nothing was proposed. " + "; ".join(errors))
        notes = _clean_text(notes, None)
        cross = src[2] != dst[2]
        leg = lambda acct, amt: {"account": acct[1], "amount": str(amt), "currency": acct[2], "date": date, "notes": notes}
        after = {"leg_a": leg(src, -mag), "leg_b": leg(dst, to_mag if cross else mag)}
        if to_mag is not None:
            after["to_amount"] = str(to_mag)
        payload = {"operation": "add_transfer", "rows": [{"before": None, "after": after}]}
        return _create(db, "add_transfer", payload, replaces,
                       f"Transfer {mag} {src[2]} from {src[1]} to {dst[1]}"
                       + (f", receiving {to_mag} {dst[2]}" if cross else "") + f" on {date}", many=False)


@_safe
def reject_proposal(proposal_id: str) -> dict:
    """Reject the caller's own pending MCP capture proposal. No code needed (D-13)."""
    try:
        pid = uuid.UUID(str(proposal_id))
    except ValueError:
        _refuse("No proposal with that id.")
    with get_session_sync() as db:
        try:
            p = scope.require_proposal(db, pid, lock=True)
        except scope.NotFound:
            _refuse("No proposal with that id.")
        if p.channel != "mcp":
            _refuse("This proposal was not created over MCP; reject this in monai.")
        if p.operation not in MCP_OPS:
            _refuse("Only transaction, transfer, trade and edit proposals can be rejected over MCP; reject this in monai.")
        if p.status != "pending":
            _refuse(f"This proposal is already {p.status}.")
        transition(p, "rejected")  # locked proposals may be rejected too
        db.commit()
        return {"proposal_id": str(p.id), "status": "rejected"}


# ---------------------------------------------------------------------------
# confirm_proposal: approval by the code shown in monai (D-09..D-12)
# ---------------------------------------------------------------------------

_NO_CODE = "A code is required. Ask the owner for the 6-character code shown in monai; never guess a code."
_NOT_MCP = "This proposal was not created over MCP; approve this in monai."
_LOCKED = "This proposal is locked after 5 wrong codes; the owner can approve it in monai."
_EXPIRED = "This proposal expired; propose it again."
_APPLY_FAILED = "monai could not apply this proposal; nothing was changed. The owner can review it in monai."


def _normalize_code(code: str | int) -> str:
    """Crockford-style: drop spaces/hyphens, uppercase, O->0, I and L->1 (D-09)."""
    return re.sub(r"[\s-]", "", str(code)).upper().translate(str.maketrans("OIL", "011"))


def _confirm_with_code(db: Session, pid: uuid.UUID, code_norm: str) -> dict:
    """Check order per D-10; the submitted code is compared in Python, never sent to SQL."""
    from fastapi import HTTPException

    from backend.main import _execute_and_commit, _require_pending

    try:
        p = scope.require_proposal(db, pid, lock=True)
    except scope.NotFound:
        _refuse("No proposal with that id.")
    if p.channel != "mcp" or not p.code:
        _refuse(_NOT_MCP)
    try:
        _require_pending(p)
    except HTTPException as e:
        _refuse(_EXPIRED if e.status_code == 410 else f"This proposal is already {p.status}; nothing to confirm.")
    if p.failed_attempts >= MAX_ATTEMPTS:
        _refuse(_LOCKED)

    # ponytail: one global xact lock serializes all MCP confirms and is held through a successful
    # apply (a 500-row batch holds it for seconds); if confirms ever run concurrently, take a
    # session-level lock and release it before the execute step.
    db.execute(text("SELECT pg_advisory_xact_lock(CAST(:k AS bigint))"), {"k": _CAP_LOCK_KEY})
    failed = db.execute(text(
        "SELECT count(*) FROM audit_log WHERE entity = 'proposal' AND operation = 'mcp_confirm_failed' "
        "AND created_at >= date_trunc('hour', now())")).scalar_one()
    if failed >= HOURLY_CAP:
        reopen = db.execute(text("SELECT date_trunc('hour', now()) + interval '1 hour'")).scalar_one()
        db.rollback()
        _refuse(f"Too many wrong codes this hour; MCP confirms reopen at {reopen.isoformat(timespec='minutes')}. "
                "The owner can approve in monai.")

    if not hmac.compare_digest(code_norm.encode("utf-8", "replace"), p.code.encode()):
        fa = db.execute(
            text("UPDATE proposals SET failed_attempts = failed_attempts + 1 WHERE id = :i RETURNING failed_attempts"),
            {"i": p.id}).scalar_one()
        db.add(AuditLog(entity="proposal", entity_id=None, operation="mcp_confirm_failed", before=None,
                        after={"proposal_id": str(p.id), "failed_attempts": fa}))
        db.commit()  # commit BEFORE refusing, or the counter and audit row roll back
        _refuse("Wrong code. This proposal is now locked for MCP; the owner can approve it in monai."
                if fa >= MAX_ATTEMPTS else
                f"Wrong code. {MAX_ATTEMPTS - fa} attempts left. Ask the owner for the code shown in monai; never guess.")

    pid_s, op, rows = str(p.id), p.operation, (p.payload or {}).get("rows") or []
    skipped = sum(1 for r in rows if r.get("skip"))
    try:
        _execute_and_commit(db, p)
    except HTTPException as e:  # D-21: map by status; detail text never reaches MCP
        _refuse(ALL_SKIPPED_MSG if e.status_code == 422 and e.detail == ALL_SKIPPED_MSG else _APPLY_FAILED)
    if op == "add_transfer":
        msg = "Applied: added 1 transfer"
    elif op == "add_trades":
        n = len(rows) - skipped
        msg = f"Applied: recorded {n} trade{'' if n == 1 else 's'} ({skipped} skipped)"
    elif op == "edit_transaction":
        msg = f"Applied: edited {len(rows)} transaction{'' if len(rows) == 1 else 's'}"
    else:
        n = len(rows) - skipped
        msg = f"Applied: added {n} transaction{'' if n == 1 else 's'} ({skipped} skipped)"
    return {"proposal_id": pid_s, "status": "confirmed", "message": msg}


@_safe
def confirm_proposal(proposal_id: str, code: str | int) -> dict:
    """Apply an MCP proposal with the 6-character code the owner sees in monai."""
    code_norm = _normalize_code(code)
    if not code_norm:
        _refuse(_NO_CODE)  # not an attempt: no DB access
    try:
        pid = uuid.UUID(str(proposal_id))
    except ValueError:
        _refuse("No proposal with that id.")
    with get_session_sync() as db:
        return _confirm_with_code(db, pid, code_norm)


# Registered on FastMCP only, never in tools.TOOLS (D-02).
WRITE_TOOLS = {
    "propose_transactions": propose_transactions,
    "propose_transfer": propose_transfer,
    "propose_trades": propose_trades,
    "propose_transaction_edits": propose_transaction_edits,
    "confirm_proposal": confirm_proposal,
    "reject_proposal": reject_proposal,
}
