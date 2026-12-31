"""Static SQL guard for read isolation (Phase 48 D-21), committed red before any scoping code.

What it flags: a unit of backend/*.py (a module-level assignment, a top-level function, or a
class method; a nested function belongs to its enclosing unit) that
  * has a string constant (f-string literal parts included, docstrings excluded) reading an
    owned table or view: FROM or JOIN accounts, transactions, transactions_idr,
    cashflow_transactions, platforms, holdings, portfolio_events, closed_positions,
    portfolio_value_history, net_worth_corrections, threads, messages, attachments,
    proposals or price_cache; or
  * calls select(...) or .query(...) with an owned model anywhere in its arguments, or
    .get(...) with an owned model first (Account, Platform, Transaction, Holding,
    PortfolioEvent, ClosedPosition, PortfolioValueHistory, Thread, Message, Attachment,
    Proposal, PriceCache).
What clears it: a scope marker in the same unit, an ALLOW entry (a read that must see every
row, with the reason) or a PENDING entry (a write another phase scopes). A marker is an
attribute of `scope` or a name imported from it among VISIBLE_ACCOUNT_IDS, OWNED_PLATFORM_IDS,
OWNED_ACCOUNT_IDS, uid_params, visible_account_ids, owned_platform_ids, owned_account_ids,
resolve_writable_account, proposal_audience, current_user_id, or any name starting require_; or the literal
`:uid` inside a string constant of the unit. Setting a user (scope.as_user, CURRENT_USER_ID) is
not scoping a read, so it is not a marker.

WR-02 (Phase 49): a write stamp is not scoping. A `:uid` inside a string that starts with
INSERT, UPDATE or DELETE does not mark the unit, and `current_user_id` marks it only inside a
comparison or inside the arguments of a `.where(...)` or `.filter(...)` call (a read
predicate), never as a value written into a row. `require_*` and the other markers count anywhere.

Limits: it proves a marker is present in each unit, not that it is applied to the right alias,
so the behavioural harness (test_leak_harness.py) is the proof of correctness and this is the
tripwire for new code. backend/evals/ and backend/tests_live_audit/ are outside its glob.

An ALLOW or PENDING key that no longer names a flagged, unmarked unit fails, so the lists
cannot go stale. Keys are (filename, unit); (filename, "*") covers a whole file. A miss
prints as `MISS <file>:<line> <unit>`.
"""

import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

OWNED_TABLES = (
    "transactions_idr", "cashflow_transactions", "transactions", "accounts", "platforms", "holdings",
    "portfolio_events", "closed_positions", "portfolio_value_history", "net_worth_corrections",
    "threads", "messages", "attachments", "proposals", "price_cache",
)
OWNED_MODELS = frozenset({
    "Account", "Platform", "Transaction", "Holding", "PortfolioEvent", "ClosedPosition",
    "PortfolioValueHistory", "Thread", "Message", "Attachment", "Proposal", "PriceCache",
})
MARKERS = frozenset({
    "VISIBLE_ACCOUNT_IDS", "OWNED_PLATFORM_IDS", "OWNED_ACCOUNT_IDS", "uid_params", "visible_account_ids",
    "owned_platform_ids", "owned_account_ids", "resolve_writable_account", "proposal_audience", "current_user_id",
})
_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE")
_STAMP_ONLY = "current_user_id"  # a marker only inside a read predicate (WR-02)
_PREDICATE_CALLS = frozenset({"where", "filter"})
_SQL_READ = re.compile(r"\b(?:FROM|JOIN)\s+(?:" + "|".join(OWNED_TABLES) + r")\b", re.IGNORECASE)


def _is_marker(name: str) -> bool:
    return name in MARKERS or name.startswith("require_")


# ---------------------------------------------------------------------------
# ALLOW: reads that must see every row (system jobs, id-derived reads, hand-run scripts).
# ---------------------------------------------------------------------------
ALLOW: dict = {
    ("prices.py", "refresh_all_prices"): "system job: fetches every user's tickers once (D-11a)",
    ("prices.py", "_latest_price_row"): "owner-blind staleness check by design (D-20a)",
    ("portfolio.py", "_realized_for_position"): "id-derived: keyed by a position the caller already scoped",
    ("portfolio.py", "_latest_price"): "owner-aware by the platform owner passed in (D-19)",
    ("ext_calls.py", "guard_secrets"): "outbound secret guard must see every pending token",
    ("query.py", "_extract_proposals"): "id-derived: ids come from the user's own run",
    ("query.py", "reject_run_proposals"): "id-derived: ids come from the user's own run",
    ("chat_service.py", "_persist_end"): "id-derived: the run's thread passed the ownership check at turn start",
    ("chat_service.py", "_cas_write"): "id-derived: compact_thread runs only after the route's ownership check",
    ("chat_tools.py", "_load"): "derives through the thread already checked at turn start",
    ("chat_tools.py", "read_attachment"): "id-derived: the account comes from an attachment of the checked thread",
    ("main.py", "delete_account"): "id-derived: _require_deletable_account loads it through scope.require_owned_account first",
    ("main.py", "category_affected_count"): "admin-only via Depends(require_admin): counts every user's transactions in the one category tree (D-19)",
    ("main.py", "delete_category"): "category-in-use guard stays global (a category is one household tree)",
    ("scope.py", "visible_account_ids"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "owned_account_ids"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "owned_platform_ids"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_account"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "resolve_writable_account"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_transaction"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_holding"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_portfolio_event"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_attachment"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "_proposal_scope_ids"): "the scope helper itself: this function is the scoping marker",
    ("scope.py", "require_proposal"): "the scope helper itself: this function is the scoping marker",
    ("main.py", "_closed_out"): "id-derived: the record came through scope.require_closed_position, its platform is the caller's",
    ("portfolio.py", "recompute_holding_from_events"): "id-derived: the (ticker, platform) slice of a platform the caller loaded through scope.require_platform",
    ("writes.py", "currency_of_holding"): "id-derived: the platform came through scope.require_platform",
    ("writes.py", "_check_position_target"): "id-derived: the platform came through scope.require_platform",
    ("writes.py", "_refuse_oversell"): "id-derived: the event was just written on a platform loaded through scope.require_platform",
    ("writes.py", "_ledger_negative"): "id-derived: the platform came from an event loaded through scope.require_portfolio_event",
    ("writes.py", "close_position_if_flat"): "id-derived: the platform came through scope.require_platform (or the hand-run close script, which acts as the admin)",
    ("writes.py", "apply_edit_portfolio_event"): "id-derived: the event loads through scope.require_portfolio_event and its cash leg is checked visible",
    ("writes.py", "apply_delete_portfolio_event"): "id-derived: the event loads through scope.require_portfolio_event and its cash leg is checked visible",
    ("writes.py", "holding_delete_refusal"): "id-derived: the holding was loaded through scope.require_holding by every caller",
    ("parity_047.py", "*"): "hand-run read-only parity script, all rows, acts as the admin",
    ("convert_platform_to_usd.py", "*"): "hand-run script, all rows, acts as the admin",
    ("backfill_coin_fees.py", "*"): "hand-run script, all rows, acts as the admin",
    ("close_zero_positions.py", "*"): "hand-run script, all rows, acts as the admin",
}

# ---------------------------------------------------------------------------
# PENDING: writes (and write-side name resolution) that another phase scopes.
# ---------------------------------------------------------------------------
PENDING: dict = {}


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------


def _doc_ranges(tree: ast.AST) -> list:
    """(lineno, end_lineno) of every docstring expression in the module."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                out.append((first.lineno, first.end_lineno))
    return out


def _units(tree: ast.Module):
    """(name, node) per module-level assignment, top-level function and class method."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if names:
                yield "/".join(names), node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{sub.name}", sub


def _model_names(call: ast.Call, *, first_only: bool) -> bool:
    """An owned model Name as the first argument, or anywhere in the arguments."""
    if first_only:
        return bool(call.args) and isinstance(call.args[0], ast.Name) and call.args[0].id in OWNED_MODELS
    return any(isinstance(n, ast.Name) and n.id in OWNED_MODELS for a in call.args for n in ast.walk(a))


def _scope_names(tree: ast.Module) -> dict:
    """Local name -> scope name for `from backend.scope import X as Y` (a bare `require_api_key` is not a marker)."""
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[-1] == "scope":
            out.update({a.asname or a.name: a.name for a in n.names if _is_marker(a.name)})
    return out


def _predicate_ids(node: ast.AST) -> set:
    """ids of the nodes inside a comparison or inside the arguments of a .where()/.filter() call."""
    out: set = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Compare):
            out.update(id(m) for m in ast.walk(n))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _PREDICATE_CALLS:
            out.update(id(m) for a in (*n.args, *(k.value for k in n.keywords)) for m in ast.walk(a))
    return out


def _flagged_and_marked(node: ast.AST, docs: list, imported: dict) -> tuple:
    flagged = marked = False
    predicate = _predicate_ids(node)
    shadowed = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
        a.arg == "scope" for a in node.args.args + node.args.kwonlyargs)
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            if any(a <= n.lineno <= b for a, b in docs):
                continue
            if _SQL_READ.search(n.value):
                flagged = True
            if ":uid" in n.value and not n.value.strip().upper().startswith(_WRITE_VERBS):
                marked = True
        elif isinstance(n, ast.Call):
            fn = n.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name in ("select", "query") and _model_names(n, first_only=False):
                flagged = True
            elif name == "get" and isinstance(fn, ast.Attribute) and _model_names(n, first_only=True):
                flagged = True
        if isinstance(n, ast.Name) and n.id in imported:
            if imported[n.id] != _STAMP_ONLY or id(n) in predicate:
                marked = True
        elif (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "scope"
              and not shadowed and _is_marker(n.attr)):
            if n.attr != _STAMP_ONLY or id(n) in predicate:
                marked = True
    return flagged, marked


def _scan_source(filename: str, source: str) -> list:
    """Flagged units that carry no scope marker, as (unit, lineno)."""
    tree = ast.parse(source)
    docs = _doc_ranges(tree)
    imported = _scope_names(tree)
    out = []
    for unit, node in _units(tree):
        flagged, marked = _flagged_and_marked(node, docs, imported)
        if flagged and not marked:
            out.append((unit, node.lineno))
    return out


def _scan() -> dict:
    """filename -> [(unit, lineno)] of flagged, unmarked units across backend/*.py."""
    return {p.name: found for p in sorted(BACKEND.glob("*.py"))
            if (found := _scan_source(p.name, p.read_text()))}


def _covered(table: dict, fname: str, unit: str) -> bool:
    return (fname, unit) in table or (fname, "*") in table


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_guard_flags_an_unscoped_read():
    def flagged(src: str) -> list:
        return [u for u, _ in _scan_source("synthetic.py", src)]

    assert flagged('def f(c):\n    return c.execute(text("SELECT id FROM accounts WHERE id = 1"))') == ["f"]
    assert flagged("def g(db):\n    return db.execute(select(Account))") == ["g"]
    assert flagged("def h(db, i):\n    return db.get(Thread, i)") == ["h"]
    assert flagged("def k(db):\n    return db.query(Holding).all()") == ["k"]
    assert flagged("def m(db):\n    return db.query(func.sum(ClosedPosition.realized_pnl))") == ["m"]
    assert flagged('Q = "select 1 from transactions_idr t join accounts a on a.id = t.account_id"') == ["Q"]
    assert flagged("class C:\n    def go(self, db):\n        return db.get(Proposal, 1)") == ["C.go"]
    assert flagged("def n(db):\n    return db.get(settings, 1) or d.get(Account.name)") == []  # not an owned read
    assert flagged('def doc():\n    """Reads FROM accounts, says the docstring."""\n    return 1') == []
    # the same units pass once they carry a marker; setting a user is not a marker
    assert flagged('def f(c):\n    return text("SELECT id FROM accounts WHERE id IN " + scope.VISIBLE_ACCOUNT_IDS)') == []
    assert flagged('def f(c):\n    return text("SELECT id FROM accounts WHERE owner_user_id = :uid")') == []
    assert flagged("def g(db):\n    scope.require_account(db, 1)\n    return db.execute(select(Account))") == []
    imp = "from backend.scope import visible_account_ids\n"
    assert flagged(imp + "def g(db):\n    return db.execute(select(Account)).where(Account.id.in_(visible_account_ids()))") == []
    assert flagged("def g(db, require_api_key):\n    require_api_key()\n    return db.get(Thread, 1)") == ["g"]  # not scope's
    assert flagged("def g(db):\n    with scope.as_user(1):\n        return db.execute(select(Account))") == ["g"]
    assert flagged("def g(db):\n    scope.CURRENT_USER_ID.get()\n    return db.get(Thread, 1)") == ["g"]
    # WR-02: a write stamp is not scoping (`:uid` in an INSERT, current_user_id() as a written value)
    stamp = ('def w(db, x):\n    db.get(Account, x)\n'
             '    db.execute(text("INSERT INTO accounts (name, owner_user_id) VALUES (:n, :uid)"),'
             ' {"n": "a", "uid": scope.current_user_id()})')
    assert flagged(stamp) == ["w"]
    assert flagged(imp.replace("visible_account_ids", "current_user_id") + "def w(db, x):\n    db.get(Account, x)\n"
                   "    return Account(name='a', owner_user_id=current_user_id())") == ["w"]
    assert flagged('def w(db, x):\n    db.get(Account, x)\n    db.execute(text("update accounts set a = :uid"))') == ["w"]
    # a read predicate still counts, and so do require_* and the write-side resolvers
    assert flagged("def r(db):\n    return db.query(Account).filter(Account.owner_user_id == scope.current_user_id())") == []
    assert flagged("def r(db):\n    return db.execute(select(Account).where(Account.owner_user_id == scope.current_user_id()))") == []
    assert flagged("def r(db, x):\n    return db.get(Account, x) if scope.current_user_id() == 1 else None") == []
    assert flagged("def r(db):\n    return db.query(Account).filter(Account.id.in_(scope.visible_account_ids()))") == []
    assert flagged("def r(db, x):\n    scope.require_account(db, x)\n    return db.get(Account, x)") == []
    assert flagged("def r(db, x):\n    scope.resolve_writable_account(db, x)\n    return db.get(Account, x)") == []
    assert flagged("def r(db, x):\n    return db.get(Account, x) and scope.OWNED_ACCOUNT_IDS") == []


def test_allow_and_pending_entries_are_live():
    found = _scan()
    both = sorted(set(ALLOW) & set(PENDING))
    assert not both, f"an entry is either ALLOW or PENDING, not both: {both}"
    for label, table in (("ALLOW", ALLOW), ("PENDING", PENDING)):
        stale = []
        for fname, unit in table:
            units = {u for u, _ in found.get(fname, [])}
            if not units or (unit != "*" and unit not in units):
                stale.append(f"{label} ({fname!r}, {unit!r}) names no flagged, unscoped unit")
        assert not stale, "stale entries (remove them):\n  " + "\n  ".join(stale)
    for key, (phase, reason) in PENDING.items():
        assert phase in (49, 50, 51) and reason, f"PENDING {key} needs a phase and a reason"
    for key, reason in ALLOW.items():
        assert reason, f"ALLOW {key} needs a reason"


def test_no_pending_50_units():
    """Phase 50 is done when no unit is tagged 50 and no ALLOW reason waits for it (D-01)."""
    left = sorted(f"{f}:{u}" for (f, u), (phase, _) in PENDING.items() if phase == 50)
    left += sorted(f"{f}:{u} (ALLOW: {why})" for (f, u), why in ALLOW.items() if "Phase 50" in why)
    assert not left, f"units still waiting for Phase 50: {left}"


def test_no_pending_51_units():
    """Phase 51 is done when no unit is tagged 51 and no ALLOW reason waits for it (D-01)."""
    left = sorted(f"{f}:{u}" for (f, u), (phase, _) in PENDING.items() if phase == 51)
    left += sorted(f"{f}:{u} (ALLOW: {why})" for (f, u), why in ALLOW.items() if "Phase 51" in why)
    assert not left, f"units still waiting for Phase 51: {left}"


def test_owned_reads_are_scoped():
    misses = [
        f"MISS {fname}:{line} {unit}"
        for fname, units in _scan().items()
        for unit, line in units
        if not _covered(ALLOW, fname, unit) and not _covered(PENDING, fname, unit)
    ]
    assert not misses, (
        f"{len(misses)} unit(s) read an owned table or model without a scope marker, an ALLOW entry "
        "(a read that must see every row) or a PENDING entry (a write another phase scopes):\n"
        + "\n".join(misses)
    )


def test_live_audit_reconstruction_is_read_only():
    """The live-audit file runs against the live database by hand, so it must not write there (D-06).
    Read as text through ast, never imported or run: no non-docstring string constant starts with
    INSERT, UPDATE or DELETE, and nothing calls backfill_corrections (which inserts)."""
    src = (BACKEND / "tests_live_audit" / "test_reconstruction.py").read_text()
    tree = ast.parse(src)
    docs = _doc_ranges(tree)
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and not any(a <= n.lineno <= b for a, b in docs):
            if n.value.strip().upper().startswith(_WRITE_VERBS):
                found.append(f"line {n.lineno}: a string starting with {n.value.strip().split()[0].upper()}")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "backfill_corrections":
            found.append(f"line {n.lineno}: a call to backfill_corrections")
    assert not found, "the live-audit reconstruction test must stay read-only:\n  " + "\n  ".join(found)
