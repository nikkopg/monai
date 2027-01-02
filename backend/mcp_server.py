"""
MCP server — API-key-gated external tool surface (MCP-01..MCP-04, MCPW-01..03).

Registers the 18 read callables in backend.tools.READ_TOOL_NAMES (MCP-02) plus
the MCP-only reads in backend.mcp_reads and six curated write wrappers from
backend.mcp_writes (Phase 32), all with
hand-authored external-LLM-facing descriptions (D-05). The write wrappers are
registered here only and never in tools.TOOLS, so the chat agent surface is
unchanged (D-02). They only create, replace or reject pending proposals;
approval needs the 6-character code the owner reads in monai.

Each read callable self-manages its own DB session and returns a plain
JSON-serializable dict; that dict is returned unchanged as the MCP tool
result — no adapter, no formatting. FastMCP logs tool arguments, so an
argument-redacting filter is installed at import (D-22).
"""

import functools
import logging

from fastmcp import FastMCP

from backend import scope, users
from backend.mcp_writes import NEXT_STEP, WRITE_TOOLS
from backend.mcp_reads import MCP_READS
from backend.tools import PERIODS, READ_TOOL_NAMES, TOOLS


class _RedactToolArgs(logging.Filter):
    """FastMCP logs call arguments at DEBUG and validation input at WARNING;
    a confirm code must never be written. Keep the record, drop the values."""

    def filter(self, record: logging.LogRecord) -> bool:
        args, msg = record.args, str(record.msg)
        if isinstance(args, tuple) and len(args) >= 2:
            if "Handler called:" in msg:
                record.args = (args[0], "<redacted>", *args[2:])
            elif msg.startswith("Invalid arguments for tool"):
                record.args = (args[0], "<redacted>")
        return True


for _name in ("fastmcp.server.mixins.mcp_operations", "fastmcp.server.server"):
    logging.getLogger(_name).addFilter(_RedactToolArgs())
# sse_starlette logs every SSE chunk at DEBUG, and a validation-error chunk echoes
# the submitted arguments; pin it so a root DEBUG setting cannot log a code (T-32-38).
logging.getLogger("sse_starlette").setLevel(logging.INFO)

# Valid named periods, shared across every period-taking tool's description
# (D-05) — sourced from backend.tools.PERIODS, never hard-coded.
_PERIOD_HELP = (
    "period must be one of: " + ", ".join(p for p in PERIODS if p != "custom")
    + '. Or pass period="custom" with ISO start_date and end_date (YYYY-MM-DD, end_date inclusive).'
)

# Phase 45 (D-15): the money reads carry a deterministic fx_note; every one says to repeat it.
_FX_HELP = " If the result has fx_note, repeat it in your answer."

# Hand-authored, external-LLM-facing descriptions (D-05). Reuses each
# callable's docstring prose as a base where it already reads well.
MCP_DESCRIPTIONS: dict[str, str] = {
    "spending_total": "Total money spent (expenses only, transfers excluded) over a period. " + _PERIOD_HELP + _FX_HELP,
    "income_total": "Total money received (income only, transfers excluded) over a period. " + _PERIOD_HELP + _FX_HELP,
    "net_total": "Net cash flow (income minus expenses, transfers excluded) over a period. " + _PERIOD_HELP + _FX_HELP,
    "spending_by_category": (
        "Top spending categories (expenses only) over a period, rolled up to top-level "
        "category groups — each group's total includes all its descendant subcategories; "
        "per-subcategory breakdown under 'children'. Transfers and system categories "
        "excluded. " + _PERIOD_HELP
        + _FX_HELP
    ),
    "spending_in_category": (
        "Total spent in one category INCLUDING all of its descendant subcategories — a "
        "parent/group name sums its entire subtree (case-insensitive name match). "
        + _PERIOD_HELP
        + _FX_HELP
    ),
    "spending_before_after_purchase": (
        "Compare category spending before vs. after the earliest 'buy' event for a given ticker in "
        "portfolio_events, using equal-length before/after windows. Returns a structured error if no "
        "buy event exists for the ticker, or if the purchase date is today/future (no 'after' window yet)."
        + _FX_HELP
    ),
    "transaction_count": (
        "Count transactions over a period. kind: all | expense | income. " + _PERIOD_HELP
    ),
    "largest_transactions": (
        "Largest individual transactions by magnitude over a period. kind: expense | income. " + _PERIOD_HELP
        + _FX_HELP
    ),
    "average_daily_spending": "Average spending per day over a period. " + _PERIOD_HELP + _FX_HELP,
    "monthly_trend": (
        "Month-over-month income/expense/net for the last N months (months clamped to a minimum of 6; "
        "a rolling window, not a calendar-year bound). Transfers excluded. Rows hold every full month of "
        "the window plus the current month so far, with zeros for an empty month; each row has "
        "top_categories (top 5 groups) and `window` names the months."
        + _FX_HELP
    ),
    "account_balances": (
        "Every account's current balance (all its records, transfers included) plus period_net, its all-time "
        "income minus expenses without transfers. Accounts with no transactions appear with 0/0."
        + _FX_HELP
    ),
    "list_categories": (
        "The full category tree: top-level groups with nested children (id, name, kind, "
        "icon, effective color). Helps map a vague term to a real category or group name."
    ),
    "find_transactions": (
        "Search/filter individual transactions by merchant, category, period, and kind (all | expense | "
        "income); returns ids, dates, amounts, categories, merchants, and account ids. Rows are ordered "
        "most-recent-first. A category or group name goes in category, not merchant (merchant is "
        "only a payee name). " + _PERIOD_HELP
        + _FX_HELP
    ),
    "find_platforms": "Search/filter investment platforms by name substring; returns ids, names, and kinds.",
    "find_accounts": "Search/filter accounts by name substring; returns ids, names, types, and currencies.",
    "net_worth": (
        "Single trustworthy net worth = liquid accounts + investment platforms, each "
        "counted exactly once. Returns total, liquid_total, investment_total, "
        "liquid_accounts, investment_groups, accounts_covered, accounts_total. investment_groups lists every "
        "holding per platform with quantity, cost, value, realized and unrealized profit or loss and price "
        "freshness: use it for 'how are my investments doing?'."
        + _FX_HELP
    ),
    "recurring_charges": (
        "Likely recurring expense charges (subscriptions, bills, rent) detected from past "
        "transactions. Each result has a cadence (weekly/monthly/quarterly/yearly), typical amount, "
        "estimated monthly cost, last date, active/lapsed status with the next expected date (overdue=true "
        "means that date has passed), a "
        "high/medium/low confidence label and up to 12 evidence rows. Transfers, investment accounts, "
        "investment-linked rows and system categories are excluded. Takes no period: only months "
        "(lookback, 3-60, default 24) and limit (1-50, default 50). Results are detected, not confirmed."
        + _FX_HELP
    ),
    "compare_periods": (
        "Two periods side by side: spending, income and net totals plus top-level category spending, "
        "each with delta and percentage computed in code. The earlier period is the base and the later "
        "one current, whatever the argument order; pct is null when the base is zero. other_delta covers "
        "the categories not shown plus uncategorised and system rows. comparable=false flags unequal or "
        "in-progress periods, with per-day spending. all_time, open-ended custom ranges and "
        "overlapping periods are refused. "
        "period_a and period_b each take a named period or \"custom\"; custom dates go in "
        "a_start_date/a_end_date and b_start_date/b_end_date (YYYY-MM-DD, end inclusive). Named periods: "
        + ", ".join(p for p in PERIODS if p not in ("custom", "all_time")) + "."
        + _FX_HELP
    ),
    "propose_transactions": (
        "Propose transactions for the owner to approve; nothing is written until approved. "
        'Single row: rows=[{"date": "2026-01-15", "amount": -45000, "account": "Main Checking", '
        '"merchant": "Coffee Shop"}]. Up to 500 rows (for example every line read from a statement) '
        "go in one call as one batch. amount is signed (negative = expense, positive = income); "
        "account must be an existing liquid account (call find_accounts); category, if given, must be "
        "an existing category (call list_categories); dates are YYYY-MM-DD, not in the future. Rows that "
        "look like an existing transaction or another pending row (same account and amount within 3 days) "
        "are returned in duplicates for the owner to review and are still proposed. To fix a pending "
        "proposal call again with replaces=<proposal_id>. " + NEXT_STEP
    ),
    "propose_transfer": (
        "Propose one transfer between two existing liquid accounts (two ledger rows); nothing is written "
        "until approved. amount is a positive magnitude in the source account's currency: the source is "
        "debited and the destination credited. When the two accounts use different currencies pass "
        "to_amount, the positive amount the destination received in its own currency; each leg's currency "
        "comes from its account. date is YYYY-MM-DD, not in the future. replaces=<proposal_id> fixes a "
        "pending one. " + NEXT_STEP
    ),
    "propose_trades": (
        "Propose buys and sells of investments for the owner to approve, for example a whole transaction "
        "history exported from a platform; nothing is written until approved. Up to 200 trades go in one call "
        'as one batch: rows=[{"date": "2026-01-15", "side": "buy", "platform": "My Broker", "ticker": "AAA", '
        '"quantity": 10, "price": 1500, "account": "Broker Cash", "cash_amount": 15000}]. Each trade updates '
        "the holding and moves cash_amount out of (buy) or into (sell) account, so never also propose that cash "
        "as a transaction or transfer. platform must exist (call find_platforms) and account must be an existing "
        "liquid account (call find_accounts); ask the owner which account if the history does not say. Skip "
        "deposits, withdrawals, dividends, cancelled and unfilled orders, and tell the owner which lines you left "
        "out. Never guess a missing price, quantity or amount. Trades are applied by date; send same-day trades in "
        "the order they happened. Possible duplicates and each position's units before and after are returned: "
        "report both to the owner. To fix a pending proposal call again with replaces=<proposal_id>. " + NEXT_STEP
    ),
    "list_trades": (
        "Recorded buys, sells and dividends, newest first, plus positions that were fully sold. Filter by "
        "platform name, ticker and YYYY-MM-DD dates (end inclusive); page with limit (max 200) and offset until "
        "total is reached. Call it before propose_trades, and leave out trades already recorded."
    ),
    "search_ledger": (
        "Every ledger record the owner can see, newest first, including transfers, the cash side of trades and "
        "balance adjustments, which find_transactions hides. Filter by text (merchant or notes), account name, "
        "category (with subcategories), kind (expense | income | transfer), amount_min and amount_max (size, "
        "ignoring sign) and YYYY-MM-DD dates (end inclusive). Amounts are in each row's own currency: never add "
        "different currencies together, and use the total tools for totals. Page with limit (max 200) and "
        "next_offset until it is null."
    ),
    "list_proposals": (
        "Status of proposals made over MCP, newest first: pending, confirmed, rejected, expired or superseded. "
        "Pass proposal_id to check one. Use it to see whether the owner approved; it never returns a code."
    ),
    "propose_transaction_edits": (
        "Propose changes to recorded transactions for the owner to approve, for example recategorizing many: "
        'rows=[{"id": 123, "category": "Groceries"}]. Get ids from search_ledger and send only the fields that '
        "change; up to 200 rows, approved all together. category and account must already exist. Transfers, trades, "
        "coupons and balance adjustments cannot be edited here. To fix a pending proposal call again with "
        "replaces=<proposal_id>. " + NEXT_STEP
    ),
    "confirm_proposal": (
        "Apply a pending proposal this MCP client created, using the 6-character code the owner reads in "
        "monai. Never guess a code. Send the code as a string. Wrong codes count: 5 wrong codes lock the "
        "proposal for MCP, and an hourly limit stops MCP confirms. The owner can always approve in monai."
    ),
    "reject_proposal": (
        "Discard a pending proposal this MCP client created; needs no code. Proposals from other "
        "channels must be rejected in monai."
    ),
}


def _as_admin(fn):
    """Run a tool as the admin whatever ContextVar the FastMCP task inherited (D-19).
    functools.wraps keeps the signature, so the tool schemas are unchanged; no admin fails closed."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with scope.as_user(users.admin_user_id()):
            return fn(*args, **kwargs)
    return wrapper


def build_mcp() -> FastMCP:
    """Build the FastMCP instance: 18 shared reads, 3 MCP-only reads, 6 curated writes.

    Reads come from backend.tools.READ_TOOL_NAMES (the pre-mutation snapshot,
    never TOOLS directly, since TOOLS also holds the chat propose_* tools by
    the time this module loads); writes come from backend.mcp_writes.WRITE_TOOLS
    only (D-01, D-02).
    """
    mcp = FastMCP("monai finance")
    for name in READ_TOOL_NAMES:
        fn = TOOLS[name]
        mcp.tool(name=name, description=MCP_DESCRIPTIONS.get(name, fn.__doc__ or name))(_as_admin(fn))
    for name, fn in {**MCP_READS, **WRITE_TOOLS}.items():
        mcp.tool(name=name, description=MCP_DESCRIPTIONS[name])(_as_admin(fn))
    return mcp
