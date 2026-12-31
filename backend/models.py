"""
SQLAlchemy ORM models for monai.

Schema mirrors the validated PoC design (ARCHITECTURE.md), with two
production hardening changes:
  - amount uses Numeric(18, 2) instead of float (money correctness)
  - date is a real timestamp instead of TEXT

transfer_pair_id and base_currency/fx_rate are intentionally omitted from v1
(see ARCHITECTURE.md decisions D11/D12 — multi-currency confirmed a non-issue
at full scale, 0 rows skipped across 5608 transactions).

New tables (Phase 1 — consumed in Phase 2+5):
  - AuditLog      — write-operation audit trail (before/after JSONB)
  - Proposal      — pending-confirmation records; token is a separate secret column (D-11)
  - Holding       — current investment positions; quantity Numeric(28,8), avg_cost Numeric(18,2) (D-09)
  - PortfolioEvent — buy/sell/dividend history
  - PriceCache    — last known price; source='manual'|'coingecko'/etc (D-12)

Phase 41 (migration 019, external MCP):
  - McpServer, ThreadMcpServer, ExtCall
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.scope import CURRENT_PROPOSAL_ID, CURRENT_USER_ID, current_user_id

# Phase 47 ownership (migration 026). Owner roots take `default=current_user_id`, which raises
# when no user is in context, so a create path that forgot to stamp fails loudly. Attribution
# columns take `CURRENT_USER_ID.get`, which gives NULL for a system job. No owner or actor
# column has a database default, and none declares a foreign key to users: there is no users
# model here, so the ORM would raise NoReferencedTableError at flush. Those foreign keys live
# in migration 026 only, as 020's composite FK does.


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
    # DB-enforced liquid/investment discriminator (ACCT-03, migration 010):
    # CHECK ck_accounts_type + NOT NULL + server_default 'liquid' — mirrors
    # PortfolioEvent.currency's server_default idiom.
    type: Mapped[str] = mapped_column(String(64), nullable=False, server_default="liquid")
    # IDR/USD only. The CHECK, UNIQUE (id, currency) and the composite FK
    # transactions (account_id, currency) -> accounts (id, currency) live in
    # migration 020 only: declaring them here adds a second FK path between
    # these tables and makes the Account.transactions relationship ambiguous.
    currency: Mapped[str] = mapped_column(String(8), nullable=False, server_default="IDR")

    transactions: Mapped[list["Transaction"]] = relationship(
        back_populates="account"
    )

    __table_args__ = (UniqueConstraint("owner_user_id", "name", name="uq_accounts_owner_name"),)


class Platform(Base):
    """Investment platform / broker / exchange an instrument is held on (D-17).

    Mirrors Account's shape; `holdings.platform_id` FK is nullable so existing
    (unassigned) positions remain valid. `kind` is a free-form label
    ('broker' | 'exchange' | 'wallet' | ...) — optional.
    """

    __tablename__ = "platforms"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
    kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Starting currency for a NEW ticker in the buy/sell form only; converts nothing.
    currency: Mapped[str] = mapped_column(String(8), server_default="IDR", nullable=False)

    __table_args__ = (UniqueConstraint("owner_user_id", "name", name="uq_platforms_owner_name"),)


class Category(Base):
    """Self-referential category hierarchy (up to 3 levels), CAT-01.

    `parent_id` has no `ondelete` clause — Postgres's RESTRICT default means a
    category with children (or transactions) cannot be dropped out from under
    them; the app-level block-or-reassign delete guard (Phase 11 CRUD, not
    built in this plan) pre-empts that FK violation with a clean 422. Depth
    cap (3 levels) is enforced in the write-path helper, not DDL — Postgres
    has no cheap way to declaratively cap self-reference depth (RESEARCH
    Pattern 1).

    `kind` is 'expense' | 'income' | 'transfer' (D-03) — 'transfer' is used
    only by the single system "Transfer" row; every other category is
    'expense' or 'income' inherited from its top-level group.

    `color` NULL means "inherit the parent's swatch" (D-14); `icon` is an
    emoji rendered as plain text (D-13). `is_system` is True only for the
    "Transfer" and "Uncategorized" rows (D-04) — both are protected from
    user deletion by the same reason a category can be marked non-deletable.

    Uniqueness: `(name, parent_id)` covers sibling uniqueness under the same
    parent, but Postgres treats NULL `parent_id` values as pairwise distinct
    for a composite UNIQUE constraint — so root-level (parent_id IS NULL)
    name uniqueness needs a separate partial unique index.
    """

    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("name", "parent_id", name="uq_categories_name_parent"),
        Index(
            "uq_categories_name_root",
            "name",
            unique=True,
            postgresql_where=text("parent_id IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    # Pitfall 5 fix: annotation changed from Mapped[float] to Mapped[Decimal]
    # to match the Numeric(18,2) column type (psycopg3 returns Decimal natively).
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(8), server_default="IDR")
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    merchant: Mapped[str | None] = mapped_column(String(512), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True, index=True
    )
    is_transfer: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Nullable this phase (CAT-03 D-04) — every insert path now resolves a
    # category via resolve_category_id (plan 11-05, D-08 dual-write) before
    # writing, so no row is ever created NULL in practice; NOT NULL
    # tightening remains a separate destructive migration for later. The
    # pre-migration shim (deferred/server_default/eager_defaults=False) that
    # kept this column out of ORM reads/writes before migration 009 ran is
    # removed now that the column exists on every environment.
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id"), nullable=True, index=True,
    )
    # Liquid<->liquid transfer pairing (ACCT-03, migration 010). Plain
    # Integer, NO FK — pairing semantics (self-ref vs group) decided in
    # Phase 13.
    transfer_pair_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
    )
    # Attribution only (ownership still derives from account_id): who created and who last
    # edited the row. NULL created_by means a system job; updated_by is NULL until an edit.
    created_by_user_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=CURRENT_USER_ID.get
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, onupdate=CURRENT_USER_ID.get
    )
    # The proposal that created the row (migration 028); NULL for a direct write. No FK: a proposal
    # may be deleted or expire without touching the record.
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, default=CURRENT_PROPOSAL_ID.get
    )

    account: Mapped["Account | None"] = relationship(
        back_populates="transactions"
    )


class AuditLog(Base):
    """Write-operation audit trail — before/after state stored as JSONB (D-10)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    # The acting user; NULL for a system job.
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=CURRENT_USER_ID.get)


class Proposal(Base):
    """Pending-confirmation record for agentic write operations.

    The UUID `id` may appear in logs/URLs safely; the `token` column holds
    the actual high-entropy confirm secret (D-11). Tokens are single-use
    and operation-scoped (enforced in Phase 2). `channel`, `supersedes_id`,
    `code`, `failed_attempts` and `status_changed_at` come from migration 015.
    `turn_id` (the chat turn that created it, set from a ContextVar, D-12a) and
    `message_id` (back-filled when the turn's assistant message is persisted)
    come from migration 017; deleting a thread leaves the proposal row.
    """

    __tablename__ = "proposals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Separate high-entropy confirm token — NOT the row UUID (D-11).
    token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), server_default="pending", nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    channel: Mapped[str] = mapped_column(
        String(16), server_default="chat", nullable=False
    )
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("proposals.id"), nullable=True
    )
    # Stored MCP confirm code (X1); serialized only to approver-key callers.
    code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )
    # Every status change goes through backend/proposals.transition().
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    created_by_user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
    # Set when a person confirms or rejects; expired and superseded are system transitions.
    decided_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scope_account_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, server_default=text("'{}'")
    )


class Thread(Base):
    """One chat conversation (migration 017).

    `summary` / `summary_upto_seq` are reserved for Phase 38 compaction and
    unused until then. Deleting a thread cascades to its messages in the DB;
    proposals survive (their message_id goes NULL).
    """

    __tablename__ = "threads"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
    title: Mapped[str] = mapped_column(Text, server_default="", nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_upto_seq: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="thread",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.seq",
    )


class Message(Base):
    """One turn in a thread (migration 017): role user|assistant, status
    complete|error|cancelled (CHECK-enforced), unique (thread_id, seq)."""

    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("thread_id", "seq", name="uq_messages_thread_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, server_default="", nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), server_default="complete", nullable=False
    )
    # Never holds a proposal token or a tool result (D-11), and never a Decimal:
    # JSON round-trip before insert (AuditLog hits the same serialisation limit).
    parts: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )

    thread: Mapped["Thread"] = relationship(back_populates="messages")


class Attachment(Base):
    """A file attached to a chat thread (migration 018, Phase 39).

    `raw` is purged after 7 days (backend/attachments.purge_expired sets it
    NULL and stamps `purged_at`); `extracted_text`, `rows` and `meta` stay.
    `rows` holds Decimal amounts as strings. Deleting the thread cascades;
    deleting the message or account only NULLs the reference.
    """

    __tablename__ = "attachments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    raw: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    extracted_text: Mapped[str] = mapped_column(Text, server_default="", nullable=False)
    rows: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False
    )
    meta: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    parse_status: Mapped[str] = mapped_column(String(16), nullable=False)
    parse_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class McpServer(Base):
    """An owner-registered external MCP server (migration 019, Phase 41). Off by default.

    headers and env hold secrets: mask them on every read (settings.mask_key) and
    never put them in audit_log, the model's context or an approval card (D-04).
    approved_tools is the reviewed snapshot [{name, description, inputSchema,
    sha256}] that Enable stores; tool_policies maps a tool name to ask, always or
    deny, a missing key meaning ask; changed_count is a cache of the last-seen
    count of new or changed tools (NULL until checked).
    """

    __tablename__ = "mcp_servers"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    slug: Mapped[str] = mapped_column(String(24), unique=True, nullable=False)
    transport: Mapped[str] = mapped_column(String(8), nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    headers: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    command: Mapped[str | None] = mapped_column(String(8), nullable=True)
    args: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False
    )
    env: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False
    )
    approved_tools: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False
    )
    tool_policies: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), nullable=False
    )
    changed_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )


class ThreadMcpServer(Base):
    """Which external MCP servers a thread uses (migration 019, Phase 41)."""

    __tablename__ = "thread_mcp_servers"

    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE"), primary_key=True
    )
    server_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("mcp_servers.id", ondelete="CASCADE"),
        primary_key=True,
    )


class ExtCall(Base):
    """One external tool call: both the approval and the receipt (D-13, D-21).

    args are what the owner saw and what is sent; only the result's sha256 and
    size are kept, never the result (D-03). error holds an exception class or
    fixed copy, never exception text.
    """

    __tablename__ = "ext_calls"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    server_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mcp_servers.id", ondelete="SET NULL"), nullable=True
    )
    server_slug: Mapped[str] = mapped_column(String(24), nullable=False)
    tool: Mapped[str] = mapped_column(Text, nullable=False)
    args: Mapped[dict] = mapped_column(JSONB, nullable=False)
    args_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    leaves_machine: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    approval: Mapped[str] = mapped_column(
        String(8), server_default="pending", nullable=False
    )
    decided_via: Mapped[str | None] = mapped_column(String(8), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    receipt: Mapped[str | None] = mapped_column(String(9), nullable=True)
    result_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )


class Holding(Base):
    """Current investment position.

    quantity uses Numeric(28,8) for crypto-standard precision (D-09).
    avg_cost uses Numeric(18,2) consistent with transactions.amount (D-09).
    source of truth for current positions; portfolio_events records the history.

    Position identity is (ticker, platform_id) — Quick 260711-rb2: the same
    asset can live on multiple platforms as distinct positions. platform_id
    is REQUIRED (no more "unassigned"); ticker alone is no longer unique.
    """

    __tablename__ = "holdings"
    __table_args__ = (
        UniqueConstraint("ticker", "platform_id", name="uq_holdings_ticker_platform"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    avg_cost: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    purchase_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    currency: Mapped[str] = mapped_column(
        String(8), server_default="IDR", nullable=False
    )
    asset_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Required FK to platforms (Quick 260711-rb2, Option 1): platform is part
    # of position identity — "unassigned" is retired.
    platform_id: Mapped[int] = mapped_column(
        ForeignKey("platforms.id"), nullable=False, index=True
    )
    # Explicit CoinGecko coin-id override (Tier 1): disambiguates tickers that
    # map to multiple CoinGecko coins. None falls back to the fixed symbol map.
    coingecko_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # SBN bond terms (migration 024, quick 261117-rw1); all NULL for non-bonds. The CHECK
    # (ck_holdings_bond_terms) lives in the DB only, like platforms.currency. No relationship
    # on coupon_account_id, so Account.transactions stays unambiguous.
    coupon_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    coupon_floating: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    coupon_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    maturity_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    coupon_tax_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    coupon_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )


class PortfolioEvent(Base):
    """Buy/sell/dividend history for an investment instrument.

    Carries platform_id (Quick 260711-rb2) so recompute derives a position
    per (ticker, platform_id) — matches Holding's identity.
    """

    __tablename__ = "portfolio_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(28, 12), nullable=False)
    platform_id: Mapped[int] = mapped_column(
        ForeignKey("platforms.id"), nullable=False, index=True
    )
    # Native cost currency for this event (FX-04): the historical FX rate is
    # re-fetched by date from fx_rate_cache at compute time, not stored here.
    # Nullable + server_default 'IDR' mirrors Holding.currency's idiom;
    # validated against the parent holding's currency at write time (Plan 02).
    currency: Mapped[str | None] = mapped_column(
        String(8), server_default="IDR", nullable=True
    )
    # Liquid->investment funding pairing (ACCT-03, migration 010): mirrors
    # Holding.platform_id's FK idiom but nullable — links a buy/sell event
    # back to the liquid account that funded it.
    source_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True, index=True,
    )
    # Migration 016: links a funded buy/sell to its cash-leg Transaction
    # (source_account_id alone cannot identify the row). Unique: one cash row
    # backs at most one event, so deleting an event can only remove its own.
    transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True, unique=True, index=True,
    )
    # Migration 023 (CHECK ck_portfolio_events_fee lives in the DB only, like
    # platforms.currency): a trade fee, in coin units for 'coin', in the
    # position's currency for 'cash'. Both null when the event has none.
    fee: Mapped[Decimal | None] = mapped_column(Numeric(28, 8), nullable=True)
    fee_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)


class ClosedPosition(Base):
    """Realized P&L record for a position sold to exactly zero (quick 261107-nq6).

    Written by writes.close_position_if_flat, which then deletes the holding and
    its events. Never a Transaction: the sell's cash leg stays as it was.
    realized_pnl is IDR at trade-date rates, Numeric(28,8) like recompute's own.
    """

    __tablename__ = "closed_positions"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    platform_id: Mapped[int | None] = mapped_column(
        ForeignKey("platforms.id", ondelete="SET NULL"), nullable=True
    )
    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    close_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )


class AppSetting(Base):
    """Key-value settings store — DB overrides env-var defaults (Phase 3)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    # Column is JSONB (see migration 003) but every setting stored here is a
    # bare scalar string (provider/model names, raw keys, currency codes) —
    # JSONB stores those as JSON string scalars. Annotation matches actual
    # usage; keeping JSONB avoids a migration.
    value: Mapped[str] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )


class PriceCache(Base):
    """Last known price for an instrument.

    source: 'manual' for user-set overrides; 'coingecko', 'yfinance', etc. for
    fetched prices (D-12). All prices (fetched or manual) flow through this single
    table to give one read path for "current price".
    """

    __tablename__ = "price_cache"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(8), server_default="IDR", nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    # Manual overrides belong to a user; fetched prices stay NULL (global). No default on
    # purpose: a fetched price must never be stamped, the manual-price path sets it.
    owner_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class FxRateCache(Base):
    """Immutable historical FX rate cache, keyed by (rate_date, base, quote) (FX-05).

    Structural clone of PriceCache (same column-naming conventions) with the
    natural key swapped from `ticker` to a currency-pair-by-date tuple.
    `get_rate()` (backend/fx.py) only ever INSERTs a new row on a genuine
    cache miss — an existing (rate_date, base_currency, quote_currency) row
    is never UPDATEd, so historical-at-purchase P&L (FX-03) stays
    reproducible even as the vendor's "latest" rate moves. get_rate() commits
    that row on its own short-lived session, independent of the caller's
    transaction (WRITE-03).
    """

    __tablename__ = "fx_rate_cache"
    __table_args__ = (
        UniqueConstraint(
            "rate_date", "base_currency", "quote_currency",
            name="uq_fx_rate_cache_date_pair",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rate_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    base_currency: Mapped[str] = mapped_column(String(8), nullable=False)
    quote_currency: Mapped[str] = mapped_column(String(8), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    # The vendor's business date when it differs from rate_date (weekend or
    # holiday carry-back). NULL means the rate is for the requested date.
    rate_effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class PortfolioValueHistory(Base):
    """Daily per-position portfolio value snapshot (D-13).

    One row per holding per day (unique on (snapshot_date, ticker, platform_id),
    enforced by the migration's unique index — widened from (snapshot_date,
    ticker) in quick 260711 so a ticker held on two platforms records BOTH).
    Powers the portfolio value time-series; quantity/market_value/cost_basis
    reuse the Numeric precision conventions of Holding (28,8) and money (18,2).
    """

    __tablename__ = "portfolio_value_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(28, 8), nullable=False)
    market_value: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    cost_basis: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(8), server_default="IDR", nullable=False
    )
    # Nullable: pre-existing (pre-multi-platform) rows keep NULL; new snapshots
    # always carry the holding's platform_id (part of the widened unique key).
    platform_id: Mapped[int | None] = mapped_column(
        ForeignKey("platforms.id"), index=True, nullable=True
    )
    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False, default=current_user_id)
