"""Pydantic request/response models for the API."""

import uuid as _uuid
from datetime import date, datetime
from datetime import date as _date  # a `date: date | None = None` field would shadow the type
from decimal import Decimal
from typing import Annotated, Literal

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_serializer, field_validator

# ---------------------------------------------------------------------------
# Shared money type
# ---------------------------------------------------------------------------

# Validates as Decimal (preserving precision on the Python side), serializes
# as a JSON number (float) instead of the Pydantic v2 default string.
# Use for all amount/price/quantity fields across all schemas (D-14, D-15).
# Ref: Pydantic v2 Pitfall 4 — Decimal serializes as string without this.
MoneyDecimal = Annotated[
    Decimal,
    PlainSerializer(lambda x: float(x), return_type=float, when_used="json"),
]


class TransactionCreate(BaseModel):
    date: datetime
    amount: MoneyDecimal = Field(..., description="Signed: negative = expense, positive = income")
    # Absent means "the account's currency"; a value must match it (D-01/D-03). Clients sending "IDR" keep working.
    currency: str | None = None
    category: str | None = None
    merchant: str | None = None
    notes: str | None = None
    account: str = Field(..., description="Account name; created if it doesn't exist")
    is_transfer: bool = False


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    date: datetime
    amount: MoneyDecimal
    currency: str
    category: str | None
    raw_category: str | None
    merchant: str | None
    notes: str | None
    account_id: int | None
    is_transfer: bool
    transfer_pair_id: int | None = None  # D-02/REC-05 — collapse-pair key for the ledger
    # D-16: filled by GET /transactions from transactions_idr; null on POST/PUT responses.
    amount_idr: MoneyDecimal | None = None
    fx_rate: MoneyDecimal | None = None
    fx_rate_date: _date | None = None
    # D-16: filled by GET /transactions only; null when the row has no recorded author.
    created_by: str | None = None
    # D-11: the proposal creator's username; null for a record that did not come from a proposal.
    proposed_by: str | None = None
    # D-19/D-21/D-22: filled by GET /transactions only. A trade's cash leg is labelled and locked
    # for someone who doesn't own its platform; the ticker, platform and quantity never appear.
    trade_kind: str | None = None  # "buy", "sell", "coupon" or null
    trade_locked: bool = False
    counter_leg_hidden: bool = False  # the other leg of this transfer sits in an account the viewer can't see


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    type: str | None
    currency: str | None
    # Shared-with fields (SHARE-06): defaults fit a freshly created, private account.
    is_owner: bool = True
    owner_username: str | None = None
    member_usernames: list[str] = []
    inactive_member_usernames: list[str] = []


class MemberAdd(BaseModel):
    user_id: int


class MemberOut(BaseModel):
    id: int
    username: str
    is_active: bool = True


class MembersOut(BaseModel):
    owner: MemberOut
    members: list[MemberOut]


class SharePreviewOut(BaseModel):
    """What sharing or unsharing an account does to the chosen person's net worth (D-14).
    Only the account's own figures; nothing about the person's other accounts."""

    account_id: int
    currency: str
    balance: MoneyDecimal
    balance_idr: MoneyDecimal | None
    record_count: int
    net_worth_change_idr: MoneyDecimal | None


class DirectoryUserOut(BaseModel):
    id: int
    username: str


class CategoryRollupChild(BaseModel):
    """A subcategory's contribution to its top-level group's rollup (CAT-04)."""

    id: int
    name: str
    color: str | None  # effective (inherited) swatch, never None in practice
    icon: str | None
    total: float


class CategoryRollup(BaseModel):
    """A top-level category group's spending rollup for the dashboard donut
    (CAT-04) — id/color/icon join the hierarchy onto tools.py's
    spending_by_category rows/children, ordered by total desc."""

    id: int
    name: str
    color: str | None
    icon: str | None
    total: float
    children: list[CategoryRollupChild]


class CashflowSummary(BaseModel):
    """Single composed payload for GET /cashflow/summary (D-08)."""

    totals: dict  # {income, expense, net} as floats
    by_category: list[CategoryRollup]  # hierarchy rollup (CAT-04, was tuple rows)
    accounts: list  # rows from account_balances (id/name/current_balance/period_net)
    trend: list  # rows from monthly_trend (month/income/expense/net)
    # Additive (D-06): totals are the IDR part; USD rows without a rate are counted here.
    unconverted_count: int = 0
    unconverted_usd: float = 0.0  # signed native USD of those rows
    currency: str = "IDR"


class NetWorth(BaseModel):
    """Single composed payload for GET /net-worth (D-01, D-05, NW-01/NW-02)."""

    total: float
    liquid_total: float
    investment_total: float
    liquid_accounts: list  # rows from account_balances filtered to type='liquid'
    investment_groups: list  # rows from portfolio_summary.groups
    accounts_covered: int
    accounts_total: int
    # Additive (D-12): /net-worth builds NetWorth(**result), so keys without a field here are dropped.
    currency: str = "IDR"
    fx_excluded: list = []  # liquid accounts left out for want of a rate
    notice: str | None = None
    fx_note: str | None = None


class TransactionUpdate(BaseModel):
    """Partial-update body for editing a transaction — all fields Optional.

    None means "keep existing", matching the after.get(...) is not None
    semantics used by the shared write-tool helpers / propose_edit_transaction.
    """

    date: str | None = None
    amount: MoneyDecimal | None = None
    category: str | None = None
    merchant: str | None = None
    account: str | None = None
    notes: str | None = None
    is_transfer: bool | None = None


class BulkDeleteRequest(BaseModel):
    """Body for POST /transactions/bulk-delete (D-03/REC-03)."""

    ids: list[int]


class BulkRecategorizeRequest(BaseModel):
    """Body for POST /transactions/bulk-recategorize (D-03/REC-03)."""

    ids: list[int]
    category: str


class BulkActionResponse(BaseModel):
    """Shared response shape for both bulk endpoints (D-03) — partial
    failure is surfaced in skipped[{id, reason}], never a raw 500."""

    deleted: list[int] = []
    recategorized: list[int] = []
    skipped: list[dict] = []


class AccountCreate(BaseModel):
    name: str
    type: str | None = None
    currency: str | None = "IDR"
    opening_balance: MoneyDecimal | None = None  # in the account's own currency


class AccountUpdate(BaseModel):
    """Partial-update body for editing an account — all fields Optional."""

    name: str | None = None
    type: str | None = None
    currency: str | None = None


class PlatformCreate(BaseModel):
    name: str
    kind: str | None = None
    currency: str | None = "IDR"


class PlatformUpdate(BaseModel):
    """Partial-update body for editing a platform — all fields Optional."""

    name: str | None = None
    kind: str | None = None
    currency: str | None = None


class PlatformOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    kind: str | None
    currency: str


# ---------------------------------------------------------------------------
# Investments (INV-01/06/07) — event ledger, holdings, composed summary
# ---------------------------------------------------------------------------


class PortfolioEventCreate(BaseModel):
    """Buy/sell/dividend event body (INV-07, D-01). POST /portfolio-events accepts
    dividends only; buys and sells use the funded routes, which require a liquid account.

    event_type is a locked literal set — a value outside {buy,sell,dividend}
    (e.g. "gift") is rejected with a 422 at the schema boundary BEFORE the
    recompute runs (T-05-03-EVT). quantity/price must be positive (V5).
    Convention for a lump-sum dividend: quantity=1, price=amount.
    """

    ticker: str
    event_type: Literal["buy", "sell", "dividend"]
    quantity: MoneyDecimal = Field(..., gt=0, description="Units; must be positive")
    price: MoneyDecimal = Field(
        ..., gt=0,
        description="Price per unit (or dividend amount) in the event's native "
                    "currency (see `currency`), positive; converted to IDR "
                    "internally at the trade-date FX rate — do NOT pre-convert.",
    )
    date: date
    platform_id: int = Field(..., description="Required — position identity is (ticker, platform_id)")
    asset_type: str | None = None
    currency: str | None = Field(
        None, description="Native currency of price; must match the parent holding's currency if one exists"
    )


class PortfolioEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    date: date
    ticker: str
    event_type: str
    quantity: MoneyDecimal
    price: MoneyDecimal
    # Migration 016 link to the cash-leg Transaction; cash_amount is that leg's
    # magnitude, filled only by GET /portfolio-events.
    transaction_id: int | None = None
    cash_amount: MoneyDecimal | None = None
    currency: str | None = None
    # Migration 023: the fee, and the filled quantity (stored quantity with a coin
    # fee added back on a buy / taken off on a sell), filled only by GET /portfolio-events.
    fee: MoneyDecimal | None = None
    fee_kind: str | None = None
    filled_quantity: MoneyDecimal | None = None


class PortfolioEventUpdate(BaseModel):
    """Partial-update body for a buy/sell/dividend event — None means keep.

    Same validation as PortfolioEventCreate; platform_id and currency are not
    editable. cash_amount is the new magnitude of the linked cash leg (the
    server applies the sign from the event type) and is only valid on a
    funded event. quantity is the FILLED quantity (as on create): the server
    re-derives the stored quantity from it and the fee, so a fee never applies
    twice. fee/fee_kind are likewise funded-only.
    """

    ticker: str | None = Field(None, min_length=1)
    event_type: Literal["buy", "sell", "dividend"] | None = None
    quantity: MoneyDecimal | None = Field(None, gt=0)
    price: MoneyDecimal | None = Field(None, gt=0)
    date: _date | None = None
    cash_amount: MoneyDecimal | None = Field(
        None, gt=0, description="New magnitude of the linked cash leg; funded events only"
    )
    fee: MoneyDecimal | None = Field(
        None, ge=0,
        description="New trade fee (0 clears it); funded events only. Units of the asset for 'coin', the position's currency for 'cash'",
    )
    fee_kind: Literal["coin", "cash"] | None = Field(
        None, description="Required with a fee above 0 unless the event already has one"
    )


# ---------------------------------------------------------------------------
# Phase 14 direct-write bodies (CHAT-09/XFER-01..03/ACCT-02) — REST path
# parallel to the confirm-before-write agent path (14-02). Every positive
# magnitude uses Field(..., gt=0); the apply_* primitives own sign
# normalization, these schemas only reject negative/zero at the boundary.
# ---------------------------------------------------------------------------


class TransferCreate(BaseModel):
    """Body for POST /transactions/transfer (XFER-01)."""

    from_account: str
    to_account: str
    amount: MoneyDecimal = Field(..., gt=0, description="Unsigned magnitude; sign is applied per leg")
    to_amount: MoneyDecimal | None = Field(
        None, gt=0,
        description="Amount received, unsigned, in the destination account's currency; "
        "required when the two accounts' currencies differ",
    )
    # Absent means the from-account's currency; a given value applies to the from leg and,
    # for a same-currency transfer, to both legs.
    currency: str | None = None
    date: str | None = None
    notes: str | None = None


class BondTerms(BaseModel):
    """SBN coupon terms (quick 261117-rw1). Decimals stay plain Decimal so model_dump(mode="json") yields strings."""

    rate: Decimal = Field(..., gt=0, lt=100, decimal_places=2, description="Coupon rate, percent per year")
    floating: bool = False
    pay_day: int = Field(..., ge=1, le=28)
    maturity_date: date
    tax_pct: Decimal = Field(Decimal(10), ge=0, lt=100, decimal_places=2)
    coupon_account_id: int


class FundedBuyCreate(BaseModel):
    """Body for POST /portfolio-events/funded-buy (XFER-03)."""

    source_account_name: str
    platform_id: int = Field(..., description="Required — position identity is (ticker, platform_id)")
    ticker: str
    quantity: MoneyDecimal = Field(..., gt=0, description="Units filled; must be positive")
    price: MoneyDecimal = Field(..., gt=0, description="Price per unit in the event's native currency")
    cash_amount: MoneyDecimal = Field(..., gt=0, description="Unsigned magnitude; the primitive always debits")
    cash_currency: str | None = None  # absent: the account's currency; a different value is refused
    event_currency: str | None = None  # absent: the holding's currency, else the account's (D-02)
    date: str | None = None
    notes: str | None = None
    asset_type: str | None = None
    fee: MoneyDecimal | None = Field(
        None, ge=0,
        description="Optional trade fee: units of the asset for kind 'coin', the position's currency for 'cash'",
    )
    fee_kind: Literal["coin", "cash"] | None = Field(
        None, description="Required with a fee above 0; a cash fee is already inside cash_amount on a buy"
    )
    bond: BondTerms | None = None


class FundedSellCreate(BaseModel):
    """Body for POST /portfolio-events/funded-sell (XFER-03)."""

    source_account_name: str
    platform_id: int = Field(..., description="Required — position identity is (ticker, platform_id)")
    ticker: str
    quantity: MoneyDecimal = Field(..., gt=0, description="Units filled; must be positive")
    price: MoneyDecimal = Field(..., gt=0, description="Price per unit in the event's native currency")
    cash_amount: MoneyDecimal = Field(..., gt=0, description="Unsigned magnitude; the primitive always credits")
    cash_currency: str | None = None  # absent: the account's currency; a different value is refused
    event_currency: str | None = None  # absent: the holding's currency, else the account's (D-02)
    date: str | None = None
    notes: str | None = None
    asset_type: str | None = None
    fee: MoneyDecimal | None = Field(
        None, ge=0,
        description="Optional trade fee: units of the asset for kind 'coin', the position's currency for 'cash'",
    )
    fee_kind: Literal["coin", "cash"] | None = Field(
        None, description="Required with a fee above 0; on a sell the cash_amount is net of a cash fee"
    )


class BalanceAdjustmentCreate(BaseModel):
    """Body for POST /accounts/{account_id}/adjust-balance (ACCT-02).

    NO gt=0 on target_balance — a target balance may legitimately be zero or
    negative (e.g. a liability account). account_id comes from the path, not
    the body.
    """

    target_balance: MoneyDecimal


class HoldingCreate(BaseModel):
    """Direct holding override body (D-03 escape hatch)."""

    ticker: str
    quantity: MoneyDecimal
    avg_cost: MoneyDecimal
    purchase_date: date | None = None
    currency: str = "IDR"
    asset_type: str | None = None
    platform_id: int = Field(..., description="Required — position identity is (ticker, platform_id)")
    coingecko_id: str | None = None
    bond: BondTerms | None = None


class HoldingUpdate(BaseModel):
    """Partial-update body for a direct holding override — all fields Optional."""

    ticker: str | None = None
    quantity: MoneyDecimal | None = None
    avg_cost: MoneyDecimal | None = None
    purchase_date: date | None = None
    asset_type: str | None = None
    platform_id: int | None = None
    coingecko_id: str | None = None
    bond: BondTerms | None = None


class HoldingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ticker: str
    quantity: MoneyDecimal
    avg_cost: MoneyDecimal
    purchase_date: date | None
    currency: str
    asset_type: str | None
    platform_id: int | None
    coingecko_id: str | None


class ClosedPositionOut(BaseModel):
    """One closed-position record (quick 261107-nq6); platform_name is null once its platform is deleted."""

    id: int
    ticker: str
    platform_id: int | None
    platform_name: str | None
    realized_pnl: MoneyDecimal
    close_date: date


class ClosedPositionUpdate(BaseModel):
    """Body for PUT /closed-positions/{id}: None keeps the value. No sign constraint, a loss is negative."""

    realized_pnl: MoneyDecimal | None = None
    close_date: date | None = None


class PortfolioSummary(BaseModel):
    """Composed GET /investments/summary payload (D-05, INV-06).

    Built from a plain dict (portfolio.portfolio_summary), not an ORM row.
    Money fields inside `groups` are Decimal; the JSON serializer below turns
    them into numbers (None stays null), python-mode dumps keep Decimals.
    """

    groups: list  # [{platform_id, platform_name, kind, subtotal, holdings:[...]}]
    asset_type_groups: list = []  # [{asset_type, total_value}] — VZ-01 pie data contract
    total_value: MoneyDecimal
    total_unrealized_pnl: MoneyDecimal
    total_realized_pnl: MoneyDecimal
    as_of: str

    # Untyped lists would emit their Decimals as strings; jsonable_encoder is the
    # same encoding /platforms/{id}/detail applies to these dicts (Decimal -> number, None -> null).
    @field_serializer("groups", "asset_type_groups", when_used="json")
    def _groups_as_json(self, value: list):
        return jsonable_encoder(value)


class ValueHistoryPointOut(BaseModel):
    """One day's point in the GET /investments/history series (VZ-02, INVX-01)."""

    date: date
    total_market_value: MoneyDecimal
    total_pnl: MoneyDecimal


class ValueHistoryResponse(BaseModel):
    """GET /investments/history payload — a list of daily points, already
    range-filtered server-side (VZ-02)."""

    points: list[ValueHistoryPointOut]


class NetWorthHistoryLiquidOut(BaseModel):
    """One month's liquid half of the composed net-worth series (NWH-02).

    Each point is the plain per-account sum of that month's records. Nulls
    here mean the month is before the first liquid record or a needed FX rate
    is missing; a liquid gap is never carried forward. `valuation_basis` is
    "ledger_plus_corrections" for every non-gap month."""

    total: MoneyDecimal | None
    by_account: dict[str, MoneyDecimal] | None
    honest: bool
    gap_reason: str | None
    valuation_basis: str | None = None


class NetWorthHistoryInvestmentOut(BaseModel):
    """One month's investment half of the composed net-worth series (NWH-02).

    A month with no usable value carries the previous known month (total,
    positions, `as_of_date` and `valuation_basis` included), so `as_of_date`
    can be earlier than the month. Nulls mean no value is known yet at or
    before that month."""

    total: MoneyDecimal | None
    by_position: dict[str, MoneyDecimal] | None
    honest: bool
    gap_reason: str | None
    valuation_basis: str | None
    as_of_date: date | None


class NetWorthHistoryRowOut(BaseModel):
    """One composed month of GET /cashflow/networth-history (NWH-02).

    total is non-null whenever both halves have a value for the month.
    liquid and investment are always present, honest or not, so Phase 23's
    split view can draw either half alone (SC4/NWH-06)."""

    month: str  # YYYY-MM
    total: MoneyDecimal | None
    honest: bool
    gap_reason: str | None
    liquid: NetWorthHistoryLiquidOut
    investment: NetWorthHistoryInvestmentOut


class NetWorthHistoryResponse(BaseModel):
    """GET /cashflow/networth-history payload (NWH-02); preserves the
    four-key envelope both reconstruction engines return.

    `liquid_drift_estimate` is the anchor-day residual (23.1 D-06): the sum
    of each anchored liquid account's positive residual, an upper bound on
    how far the months before an anchor may be overstated by recovered
    corrections. It is null when no
    live liquid account has an anchor."""

    rows: list[NetWorthHistoryRowOut]
    honest_months: list[str]
    gap_summary: dict[str, int]
    liquid_drift_estimate: MoneyDecimal | None = None
    notes: list[str] = []  # D-18: one sentence per account that stopped being shared with the viewer


class PriceOverrideRequest(BaseModel):
    """Manual price override body (INV-04, D-11, T-05-04-INP).

    price must be a positive Decimal — a negative/zero price is rejected with a
    422 at the schema boundary (V5) BEFORE apply_set_price runs.
    """

    ticker: str
    price: MoneyDecimal = Field(..., gt=0, description="New price per unit in IDR; positive")


class CategoryCreate(BaseModel):
    """Body for POST /categories (CAT-01). `kind` and `color` are required
    only at root (parent_id=None); below root, kind is always forced to the
    parent's root kind (D-03) and color may be omitted to inherit (D-14) —
    enforced in apply_add_category, not here, since the requirement is
    conditional on parent_id."""

    name: str
    parent_id: int | None = None
    kind: str | None = None
    color: str | None = None
    icon: str | None = None


class CategoryUpdate(BaseModel):
    """Partial-update body for editing a category — all fields Optional.

    Unlike AccountUpdate, the API layer reads this with model_dump(...,
    exclude_unset=True) rather than exclude_none — an explicit parent_id
    (including a future null-to-root case) must be distinguishable from
    "not provided" (see apply_edit_category).
    """

    name: str | None = None
    parent_id: int | None = None
    kind: str | None = None
    color: str | None = None
    icon: str | None = None


class CategoryNode(BaseModel):
    """One node in the GET /categories tree response (CAT-01, D-14)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    parent_id: int | None
    kind: str
    color: str | None
    effective_color: str | None
    icon: str | None
    is_system: bool
    tx_count: int
    children: list["CategoryNode"] = []


CategoryNode.model_rebuild()


class CategoryRenameRequest(BaseModel):
    old_name: str
    new_name: str


class CategoryMergeRequest(BaseModel):
    from_name: str
    into_name: str


class AffectedCountResponse(BaseModel):
    """Response shape for the category affected-count read and rename/merge
    responses, so the UI can show the count actually applied (D-09).
    """

    category: str
    affected_count: int


class QueryRequest(BaseModel):
    question: str
    thread_id: _uuid.UUID | None = None
    replace_from: _uuid.UUID | None = None  # the user message to replace (regenerate and edit, Phase 37 D-18)
    attachment_ids: list[_uuid.UUID] = Field(default_factory=list, max_length=20)  # bound to this question (Phase 39 D-03)
    mcp_server_ids: list[_uuid.UUID] = Field(default_factory=list, max_length=20)  # external servers for a NEW thread only (Phase 41 PC-03)


class ThreadTitleUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class ThreadOut(BaseModel):
    id: _uuid.UUID
    title: str
    updated_at: datetime


class ProposalLiveOut(BaseModel):
    id: str
    operation: str | None = None
    payload: dict | None = None
    status: str
    expires_at: datetime | None = None
    channel: str | None = None


class ExtCallOut(BaseModel):
    """One external tool call as card and receipt (Phase 41). Never the result."""

    id: _uuid.UUID
    message_id: _uuid.UUID | None = None
    server_slug: str
    tool: str
    args: dict
    destination: str
    leaves_machine: bool
    reason: str | None = None
    approval: str
    decided_via: str | None = None
    expires_at: datetime
    receipt: str | None = None
    error_class: str | None = None


class MessagePartsOut(BaseModel):
    steps: list[dict] = []
    proposals: list[ProposalLiveOut] = []
    notices: list[dict] = []
    error: dict | None = None
    provider: dict | None = None


class MessageOut(BaseModel):
    id: _uuid.UUID
    seq: int
    role: str
    content: str
    status: str
    created_at: datetime
    parts: MessagePartsOut


class ActiveRunOut(BaseModel):
    run_id: str


class AttachmentOut(BaseModel):
    id: _uuid.UUID
    filename: str
    kind: str
    status: str
    summary: str = ""
    row_count: int
    message_id: _uuid.UUID | None = None
    purged_at: datetime | None = None


class ThreadDetailOut(ThreadOut):
    """Thread with messages and live proposal status. The typed shape has no
    token or code field, so even a stray key from the service is dropped on
    output (T-02-07)."""

    active_run: ActiveRunOut | None = None
    messages: list[MessageOut]
    attachments: list[AttachmentOut] = []
    summary_upto_seq: int = 0
    has_summary: bool = False  # flags only: the summary text never leaves the server
    mcp_server_ids: list[_uuid.UUID] = []  # external MCP servers this thread uses (Phase 41)
    ext_calls: list[ExtCallOut] = []


class ImportResponse(BaseModel):
    parsed: int
    inserted: int
    skipped: int
    currency: str


class AttachmentUploadOut(BaseModel):
    """Upload answer (Phase 39 D-03). `attachment_id` is None when nothing was stored (a password is needed)."""

    attachment_id: _uuid.UUID | None
    thread_id: _uuid.UUID
    kind: str
    status: str  # ok | refused | llm_read | needs_password | wrong_password
    summary: str
    row_count: int


class ProposalOut(BaseModel):
    """Proposal serialized for API responses.

    NOTE: the `token` field is DELIBERATELY EXCLUDED — it is never returned
    in GET /proposals or any list/read path (T-02-07). The token is surfaced
    only in the agent_stream SSE answer event to the originating chat session.
    `code` is deliberately excluded too; only ProposalApproverOut carries it
    (D-19, D-25).
    """

    model_config = ConfigDict(from_attributes=True)

    id: _uuid.UUID
    operation: str
    payload: dict
    status: str
    expires_at: datetime
    created_at: datetime
    confirmed_at: datetime | None
    channel: str
    status_changed_at: datetime
    supersedes_id: _uuid.UUID | None
    failed_attempts: int
    # Chat provenance (261121-m17), filled by GET /proposals when message_id is
    # set: the message's thread and the user request just before it (200 chars).
    thread_id: _uuid.UUID | None = None
    request: str | None = None
    # Who proposed, who decided and whether the card is shared (D-10). GET /proposals fills
    # them; decide responses leave the defaults. scope_account_ids itself is never serialized.
    created_by: str | None = None
    decided_by: str | None = None
    shared: bool = False


class ProposalApproverOut(ProposalOut):
    """ProposalOut plus the stored confirm `code`.

    Returned only by GET /proposals, only for channel mcp rows, and only when
    the request carries a valid MONAI_APPROVER_KEY (D-19, D-20). Never a
    response_model of confirm, approve or reject (D-25).
    """

    code: str | None


class ConfirmRequest(BaseModel):
    """Body for POST /proposals/{id}/confirm."""

    token: str


class RowSkipRequest(BaseModel):
    """Body for PATCH /proposals/{id}/rows/{index}: skip and/or category (transaction batches),
    or amount (a pending SBN coupon proposal, 261117-rw1; the only field it accepts).

    An explicit null (or blank) category clears it; leaving the key out leaves it alone.
    """

    skip: bool | None = None
    category: str | None = Field(default=None, max_length=255)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)


# ---------------------------------------------------------------------------
# Settings (UI-03, UI-04) — locked enums per app_settings design
# ---------------------------------------------------------------------------

_VALID_PRICE_SOURCES = {"coingecko", "yfinance", "manual"}


class SettingsOut(BaseModel):
    """Effective settings response — built from a plain dict
    (get_effective_settings), never from an ORM row, so no from_attributes.

    llm_model and price_data_source are None for non-admins (D-18).
    """

    llm_model: str | None
    base_currency: str
    price_data_source: str | None


class SettingsUpdate(BaseModel):
    """Partial-update body for PUT /settings — all fields Optional.

    A None or blank/empty-string value for any field means "keep existing"
    (enforced server-side in backend.settings.upsert_settings).
    """

    llm_model: str | None = None
    base_currency: str | None = None
    price_data_source: str | None = None

    @field_validator("price_data_source")
    @classmethod
    def _validate_price_data_source(cls, v: str | None) -> str | None:
        if v and v not in _VALID_PRICE_SOURCES:
            raise ValueError(
                f"Invalid price_data_source={v!r}. Valid: {sorted(_VALID_PRICE_SOURCES)}"
            )
        return v


# ── External MCP servers (Phase 41) ─────────────────────────────────────────

class McpSecretIn(BaseModel):
    """A header or env entry. A value that is still the masked form keeps the stored secret (D-04)."""

    name: str = Field(min_length=1, max_length=64)
    value: str = Field(max_length=4096)


class McpServerCreate(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9-]{1,24}$")
    transport: Literal["http", "sse", "stdio"]
    url: str | None = None
    headers: list[McpSecretIn] = Field(default_factory=list, max_length=20)
    command: Literal["npx", "uvx"] | None = None
    args: list[Annotated[str, Field(min_length=1, max_length=512)]] = Field(default_factory=list, max_length=32)
    env: list[McpSecretIn] = Field(default_factory=list, max_length=20)
    acknowledged_local_read: bool = False


class McpServerUpdate(BaseModel):
    """Slug and transport are fixed at creation: a sent value is dropped (D-03)."""

    model_config = ConfigDict(extra="ignore")

    url: str | None = None
    headers: list[McpSecretIn] | None = Field(default=None, max_length=20)
    command: Literal["npx", "uvx"] | None = None
    args: list[Annotated[str, Field(min_length=1, max_length=512)]] | None = Field(default=None, max_length=32)
    env: list[McpSecretIn] | None = Field(default=None, max_length=20)
    acknowledged_local_read: bool = False


class McpSecretOut(BaseModel):
    name: str
    value_masked: str | None


class McpServerOut(BaseModel):
    id: _uuid.UUID
    slug: str
    transport: str
    url: str | None
    destination: str
    command: str | None
    args: list[str]
    headers: list[McpSecretOut]
    env: list[McpSecretOut]
    enabled: bool
    changed_count: int | None


class McpToolOut(BaseModel):
    name: str
    description: str
    input_schema: dict
    annotations: dict | None  # what the server claims; never a guarantee (D-09)
    usable_name: bool
    status: Literal["new", "changed", "unchanged"]


class McpTestOut(BaseModel):
    tools_hash: str
    tools: list[McpToolOut]
    removed: list[str]
    policies: dict[str, str]


class McpEnableIn(BaseModel):
    enabled: bool
    tools_hash: str | None = None


class McpPolicyIn(BaseModel):
    policy: Literal["ask", "always", "deny"]


class ExtDecisionIn(BaseModel):
    approve: bool


class ThreadServersIn(BaseModel):
    server_ids: list[_uuid.UUID] = Field(max_length=20)
