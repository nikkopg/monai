"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";

import { tokens, card, input, btn, btnDark, btnGhost, dangerBtn } from "../styles";
import TransactionModal, {
  type Tx as ModalTx,
  type AccountOption,
} from "../overview/TransactionModal";
import ConfirmDialog from "../overview/ConfirmDialog";
import RowMenu from "../components/RowMenu";
import Skeleton, { Bone } from "../components/Skeleton";
import { formatDateRange } from "../chat/labels";
import { fmtAmount, fmtAmountSigned, fmtRateCompare, impliedRate, rateHover, sumIdr } from "../lib/money";
import { fmtRowDate } from "../lib/inbox";
import { isSharedAccount } from "../lib/share";

// ---------------------------------------------------------------------------
// Records ledger (REC-01/02/03/05) — date-grouped transaction history with a
// full server-side filter bar, transfer-pair collapse, multi-select bulk
// delete/recategorize, and load-more paging. Pure composition: reuses
// TransactionModal (row edit + Phase-16 transfer-leg-locked mode),
// ConfirmDialog (bulk/pair delete), and the 17-03 extended GET /transactions
// + bulk endpoints. Turns ui/e2e/records.spec.ts (17-02) GREEN.
// ---------------------------------------------------------------------------

type Tx = ModalTx & {
  transfer_pair_id: number | null;
  amount_idr?: number | null;
  fx_rate?: number | null;
  fx_rate_date?: string | null;
  // Sharing fields from the backend (49-07): the browser shows these flags, it never infers them.
  created_by?: string | null;
  proposed_by?: string | null; // the proposer when someone else approved it (D-11)
  trade_kind?: "buy" | "sell" | "coupon" | null;
  trade_locked?: boolean;
  counter_leg_hidden?: boolean;
};

type RecAccount = AccountOption & { is_owner?: boolean; member_usernames?: string[] };

const GONE = "That record isn't there any more. It may have been deleted. The list has been refreshed.";
const LOCK_TRANSFER = "This transfer touches an account you can't change";
const LOCK_TRADE = "This is part of an investment trade; change it from the investment";
const TRADE_LABEL = { buy: "Investment purchase", sell: "Investment sale", coupon: "Investment income" } as const;

// Why a row can't be edited or deleted here, from the server's flags; null = free to change.
function lockReason(tx: Tx): string | undefined {
  if (tx.trade_locked) return LOCK_TRADE;
  if (tx.counter_leg_hidden) return LOCK_TRANSFER;
  return undefined;
}

// Categories are a 3-level hierarchy (GET /categories). Mirrors
// TransactionModal.tsx's local flattenCategories helper verbatim — not
// exported anywhere in the codebase today, so duplicated here rather than
// introducing a new shared module for a single small pure function.
type CategoryNode = {
  id: number;
  name: string;
  is_system: boolean;
  children: CategoryNode[];
};

function flattenCategories(
  nodes: CategoryNode[],
  depth = 0
): { name: string; depth: number }[] {
  return nodes.flatMap((n) =>
    n.is_system
      ? []
      : [
          { name: n.name, depth },
          ...flattenCategories(n.children ?? [], depth + 1),
        ]
  );
}

type LedgerRow =
  | { kind: "single"; tx: Tx }
  | { kind: "transfer-pair"; legA: Tx; legB: Tx | null };

// Copied verbatim from 17-RESEARCH.md "Code Examples > Transfer-pair
// collapse — client-side grouping (D-07)". Degrades gracefully (legB: null)
// when a filtered view only surfaces one leg of a pair — must never throw.
function collapseTransferPairs(rows: Tx[]): LedgerRow[] {
  const seen = new Set<number>();
  const result: LedgerRow[] = [];
  for (const tx of rows) {
    if (tx.transfer_pair_id == null) {
      result.push({ kind: "single", tx });
      continue;
    }
    if (seen.has(tx.transfer_pair_id)) continue; // already emitted this pair
    seen.add(tx.transfer_pair_id);
    const sibling = rows.find(
      (r) => r.transfer_pair_id === tx.transfer_pair_id && r.id !== tx.id
    );
    result.push({ kind: "transfer-pair", legA: tx, legB: sibling ?? null });
  }
  return result;
}

// Local calendar date grouping (day-group headers, D-01 presentation-only
// rule) — never UTC-slice a date string, always resolve through Date's
// local getters so "Today"/"Yesterday" match the viewer's clock.
function localDateKey(iso: string): string {
  const d = new Date(iso);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(
    2,
    "0"
  )}-${String(d.getDate()).padStart(2, "0")}`;
}

function dayLabel(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  const startOfDay = (x: Date) =>
    new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diffDays = Math.round((startOfDay(now) - startOfDay(d)) / 86400000);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  return d.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

// A USD row's "≈ IDR" line and rate hover (D-13, D-14). IDR / no currency: nothing.
// A missing IDR value reads "no rate yet" with no title, never a number.
function usdSecondary(
  currency: string | null | undefined,
  amountIdr: number | null | undefined,
  rate: number | null | undefined,
  rateDate: string | null | undefined
): { amountSecondary?: React.ReactNode; amountTitle?: string } {
  if (currency !== "USD") return {};
  if (amountIdr == null) {
    return {
      amountSecondary: <span style={{ color: tokens.color.terracottaText }}>no rate yet</span>,
    };
  }
  return { amountSecondary: `≈ ${fmtAmount(amountIdr, "IDR")}`, amountTitle: rateHover(rate, rateDate) };
}

// ---------------------------------------------------------------------------
// Ledger row shell (Component 4/5) — copied verbatim from cashflow/page.tsx's
// recent-transactions row (L742-828) with one addition: a leading 28px
// checkbox gutter (Component 6). Shared by normal rows, degraded transfer
// legs, and collapsed transfer-pair rows via props (glyph/primary/meta/
// amount vary; the shell + interaction wiring is identical).
// ---------------------------------------------------------------------------
function LedgerRowShell({
  name,
  tint,
  glyph,
  primary,
  meta,
  amountText,
  amountSecondary,
  amountTitle,
  amountColor,
  checked,
  onToggle,
  selectable,
  onEdit,
  onDelete,
  locked,
}: {
  name: string;
  tint: string;
  glyph: React.ReactNode;
  primary: React.ReactNode;
  meta: React.ReactNode;
  amountText: string;
  amountSecondary?: React.ReactNode;
  amountTitle?: string;
  amountColor: string;
  checked: boolean;
  onToggle: () => void;
  /** Select mode (261121-m17): the checkbox shows only while selecting. */
  selectable: boolean;
  onEdit: () => void;
  onDelete: () => void;
  /** Why Edit, Delete and selecting are off for this row (shown as a tooltip). */
  locked?: string;
}) {
  return (
    <div
      className="rec-row"
      style={{
        display: "flex",
        alignItems: "center",
        gap: 14,
        padding: "12px 0",
        borderTop: `1px solid ${tokens.color.borderInner}`,
      }}
    >
      {/* The label carries the 44px tap area (a checkbox cannot take ::before). */}
      {selectable && (
        <label className="tap44" style={{ width: 28, flexShrink: 0 }}>
          <input
            type="checkbox"
            aria-label={`Select ${name}`}
            checked={checked}
            onChange={onToggle}
            disabled={locked != null}
            title={locked}
          />
        </label>
      )}
      <span
        style={{
          width: 38,
          height: 38,
          borderRadius: 11,
          background: tint,
          display: "inline-flex",
          alignItems: "center",
          justifyContent: "center",
          fontSize: "var(--fs-body, 13px)",
          fontWeight: 600,
          color: tokens.color.muted3,
          flexShrink: 0,
        }}
      >
        {glyph}
      </span>
      {/* Spans, not divs, below — Playwright's `div:has-text()` idiom (used
          by records.spec.ts to locate a specific row via .first()/.last())
          matches every ANCESTOR div wrapping the text too; keeping the outer
          row above as the ONLY div in this subtree makes it the sole match. */}
      <span
        className="rec-text"
        style={{ display: "flex", flexDirection: "column", flex: 1, minWidth: 0 }}
      >
        <span
          style={{
            display: "block",
            fontSize: "var(--fs-body, 14px)",
            fontWeight: 500,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {primary}
        </span>
        <span style={{ display: "block", fontSize: "var(--fs-xs, 12px)", color: tokens.color.muted2 }}>
          {meta}
        </span>
      </span>
      <div
        className="rec-amt"
        title={amountTitle}
        style={{
          fontSize: "var(--fs-body, 14px)",
          fontWeight: 600,
          fontVariantNumeric: "tabular-nums",
          color: amountColor,
          whiteSpace: "nowrap",
        }}
      >
        {amountText}
        {amountSecondary != null && (
          <span
            style={{
              display: "block",
              textAlign: "right",
              marginTop: 4,
              fontSize: "var(--fs-xs, 12px)",
              fontWeight: 400,
              color: tokens.color.muted3,
            }}
          >
            {amountSecondary}
          </span>
        )}
      </div>
      <RowMenu
        label={`Record options: ${name}`}
        items={[
          { label: "Edit", onSelect: onEdit, disabled: locked != null, title: locked },
          { label: "Delete", onSelect: onDelete, destructive: true, disabled: locked != null, title: locked },
        ]}
      />
    </div>
  );
}

type DeleteTarget = { kind: "single"; tx: Tx } | { kind: "pair"; id: number };

// Suspense boundary: useSearchParams needs one for the production build.
export default function RecordsPage() {
  return (
    <Suspense fallback={null}>
      <RecordsInner />
    </Suspense>
  );
}

// Seeds come from a chat source-chip URL (anyone can craft one), so each is
// validated before it can reach state or the query string.
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;
// Shape alone lets 2026-02-31 through (the API rejects it), so round-trip it.
function isRealDay(d: string): boolean {
  const t = Date.parse(`${d}T00:00:00Z`);
  return ISO_DAY.test(d) && !Number.isNaN(t) && new Date(t).toISOString().slice(0, 10) === d;
}
const TX_TYPES = ["expense", "income", "transfer"];

function RecordsInner() {
  const sp = useSearchParams();
  const [accounts, setAccounts] = useState<RecAccount[]>([]);
  const [categoryTree, setCategoryTree] = useState<CategoryNode[]>([]);
  const categoryOptions = flattenCategories(categoryTree);

  // Filter bar (Component 2) — locked field order: Search, Account, Category,
  // Type, Min, Max, Show-transfers. Any change debounces a refetch (300ms)
  // and ALWAYS resets offset to 0.
  const [q, setQ] = useState("");
  const [accountId, setAccountId] = useState(() => {
    const a = sp.get("account_id") ?? "";
    return /^\d+$/.test(a) ? a : "";
  });
  const [category, setCategory] = useState(() => sp.get("category") ?? "");
  const [type, setType] = useState(() => {
    const t = sp.get("type") ?? "";
    return TX_TYPES.includes(t) ? t : "";
  });
  const [dateFrom, setDateFrom] = useState(() => {
    const d = sp.get("date_from") ?? "";
    return isRealDay(d) ? d : "";
  });
  const [dateTo, setDateTo] = useState(() => {
    const d = sp.get("date_to") ?? "";
    return isRealDay(d) ? d : "";
  });
  const [cashflow, setCashflow] = useState(
    () => sp.get("cashflow") === "1" || sp.get("cashflow") === "true"
  );
  const [amountMin, setAmountMin] = useState("");
  const [amountMax, setAmountMax] = useState("");
  const [showTransfers, setShowTransfers] = useState(true);
  // Phone only: filters other than search sit behind a toggle (F005).
  const [filtersOpen, setFiltersOpen] = useState(false);
  const activeFilters = [accountId, category, type, amountMin, amountMax].filter(Boolean).length + (showTransfers ? 0 : 1);

  const [txs, setTxs] = useState<Tx[]>([]);
  const [offset, setOffset] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editingTx, setEditingTx] = useState<ModalTx | null>(null);

  const [deletingTarget, setDeletingTarget] = useState<DeleteTarget | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  // Select mode (261121-m17): checkboxes and the bulk bar show only while selecting.
  const [selectMode, setSelectMode] = useState(false);
  // A locked row can't be selected, so it never counts toward Select all.
  const selectableIds = txs.filter((t) => !lockReason(t)).map((t) => t.id);
  const allSelected = selectableIds.length > 0 && selectableIds.every((id) => selectedIds.has(id));
  // The category list shows only after Recategorize is pressed (fast 2026-11-21).
  const [recatOpen, setRecatOpen] = useState(false);
  function endSelectMode() {
    setSelectMode(false);
    setRecatOpen(false);
    setSelectedIds(new Set());
    setSkipNote(null);
  }
  const [recatCategory, setRecatCategory] = useState("");
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false);
  const [bulkError, setBulkError] = useState<string | null>(null);
  const [skipNote, setSkipNote] = useState<string | null>(null);

  const didMountRef = useRef(false);
  // Only the latest load() may touch state; a slower, older reply is dropped.
  const loadSeq = useRef(0);

  async function loadSupport() {
    try {
      const [accR, catR] = await Promise.all([
        fetch("/api/accounts"),
        fetch("/api/categories"),
      ]);
      if (accR.ok) setAccounts(await accR.json());
      if (catR.ok) setCategoryTree(await catR.json());
    } catch {
      // filter/category selects degrade to empty lists — the ledger fetch
      // below is independent and still works.
    }
  }

  function buildParams(atOffset: number): URLSearchParams {
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (accountId) p.set("account_id", accountId);
    if (category) p.set("category", category);
    if (type) p.set("type", type);
    if (amountMin) p.set("amount_min", amountMin);
    if (amountMax) p.set("amount_max", amountMax);
    if (dateFrom) p.set("date_from", dateFrom);
    if (dateTo) p.set("date_to", dateTo);
    if (cashflow) p.set("cashflow", "true");
    p.set("include_transfers", String(showTransfers));
    p.set("limit", "100");
    p.set("offset", String(atOffset));
    return p;
  }

  async function load(reset: boolean) {
    const seq = ++loadSeq.current;
    const atOffset = reset ? 0 : offset;
    setLoading(true);
    setError(null);
    try {
      const r = await fetch(`/api/transactions?${buildParams(atOffset).toString()}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const rows: Tx[] = await r.json();
      if (seq !== loadSeq.current) return;
      setTxs((prev) => (reset ? rows : [...prev, ...rows]));
      setOffset(atOffset + rows.length);
      setHasMore(rows.length === 100);
    } catch {
      if (seq !== loadSeq.current) return;
      setError(
        "Couldn't load your records. Check the backend is running and reload the page."
      );
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }

  async function refresh() {
    await load(true);
  }

  useEffect(() => {
    loadSupport();
    load(true);
  }, []);

  // Debounced refetch on any filter change (REC-02) — offset always resets.
  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      return;
    }
    const timer = setTimeout(() => load(true), 300);
    return () => clearTimeout(timer);
  }, [q, accountId, category, type, amountMin, amountMax, showTransfers, dateFrom, dateTo, cashflow]);

  // Bulk-recategorize target defaults to the first non-system category once
  // the tree loads (Copywriting Contract).
  useEffect(() => {
    if (categoryOptions.length && !recatCategory) {
      setRecatCategory(categoryOptions[0].name);
    }
  }, [categoryTree]);

  function accountName(id: number | null): string {
    return accounts.find((a) => a.id === id)?.name ?? "Unknown";
  }

  // A shared account's rows say who added them (the viewer's own included).
  function addedBy(tx: Tx): string {
    const shared = isSharedAccount(accounts.find((x) => x.id === tx.account_id));
    if (!shared || !tx.created_by) return "";
    return tx.proposed_by && tx.proposed_by !== tx.created_by
      ? ` · Proposed by ${tx.proposed_by} · approved by ${tx.created_by}`
      : ` · Added by ${tx.created_by}`;
  }

  function toggleSelection(ids: number[]) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      const allSelected = ids.every((id) => next.has(id));
      if (allSelected) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  }

  async function confirmDelete() {
    if (!deletingTarget) return;
    setDeleteError(null);
    const id = deletingTarget.kind === "single" ? deletingTarget.tx.id : deletingTarget.id;
    try {
      const r = await fetch(`/api/transactions/${id}`, { method: "DELETE" });
      if (r.ok) {
        setDeletingTarget(null);
        await refresh();
      } else if (r.status === 404) {
        // Stale page: the row is gone (or never was the viewer's to see).
        setDeletingTarget(null);
        setDeleteError(GONE);
        await refresh();
      } else {
        let detail = `HTTP ${r.status}`;
        try {
          const errBody = await r.json();
          detail = errBody?.detail ?? detail;
        } catch {
          // keep the status-based detail
        }
        setDeleteError(`Couldn't save transaction: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setDeleteError(
        `Couldn't save transaction: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  async function doBulkRecategorize() {
    setBulkError(null);
    setSkipNote(null);
    try {
      const r = await fetch("/api/transactions/bulk-recategorize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: Array.from(selectedIds), category: recatCategory }),
      });
      if (r.ok) {
        const body = await r.json();
        endSelectMode();
        if (body.skipped?.length) {
          setSkipNote(
            `${body.recategorized?.length ?? 0} recategorized. ${
              body.skipped.length
            } transfer legs skipped. Transfers are categorized automatically.`
          );
        }
        await refresh();
      } else {
        let detail = `HTTP ${r.status}`;
        try {
          const errBody = await r.json();
          detail = errBody?.detail ?? detail;
        } catch {
          // keep the status-based detail
        }
        setBulkError(`Couldn't recategorize these records: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setBulkError(
        `Couldn't recategorize these records: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  async function doBulkDelete() {
    setBulkError(null);
    setSkipNote(null);
    try {
      const r = await fetch("/api/transactions/bulk-delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: Array.from(selectedIds) }),
      });
      if (r.ok) {
        const body = await r.json().catch(() => null);
        setBulkDeleteOpen(false);
        if (body && body.skipped?.length) {
          const skipped: { id: number; reason: string }[] = body.skipped;
          const why = Array.from(new Set(skipped.map((s) => s.reason))).join("; ");
          if (!body.deleted?.length) {
            // Every row was refused: say why, keep the selection.
            setBulkError(`Couldn't delete these records: ${why}. Nothing was changed.`);
          } else {
            // Partial (WR-07): stay in select mode with only the refused rows selected.
            const n = skipped.length;
            const total = body.deleted.length + n;
            setSelectedIds(new Set(skipped.map((s) => s.id)));
            setSkipNote(
              `Deleted ${body.deleted.length} of ${total} records. ${n} couldn't be deleted: ${why}. ` +
                (n === 1 ? "It is still selected." : "They are still selected.")
            );
          }
        } else {
          endSelectMode();
        }
        await refresh();
      } else {
        let detail = `HTTP ${r.status}`;
        try {
          const errBody = await r.json();
          detail = errBody?.detail ?? detail;
        } catch {
          // keep the status-based detail
        }
        setBulkError(`Couldn't delete these records: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setBulkError(
        `Couldn't delete these records: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  function ledgerRowFor(row: LedgerRow) {
    if (row.kind === "single") {
      const tx = row.tx;
      // Someone else's trade cash leg: a fixed label, never the ticker, platform or quantity (D-21).
      const trade = tx.trade_locked ? (tx.trade_kind ? TRADE_LABEL[tx.trade_kind] : "Investment") : null;
      const isIncome = tx.amount >= 0 && !tx.is_transfer;
      const tint = tx.is_transfer
        ? tokens.color.tintNeutral
        : isIncome
        ? tokens.color.tintGreen
        : tokens.color.tintWarm;
      return (
        <LedgerRowShell
          key={tx.id}
          name={`${trade ?? (tx.merchant || tx.category || "Transaction")} on ${fmtRowDate(tx.date)}`}
          tint={tint}
          glyph={(trade ?? (tx.category || tx.merchant || "?")).slice(0, 1).toUpperCase()}
          primary={trade ?? (tx.merchant || tx.category || "Transaction")}
          meta={
            trade
              ? `Investment · ${fmtRowDate(tx.date)}${addedBy(tx)}`
              : `${(tx.category || "Uncategorized") + (tx.is_transfer ? " · transfer" : "")} · ${fmtRowDate(tx.date)}${addedBy(tx)}`
          }
          locked={lockReason(tx)}
          amountText={fmtAmountSigned(tx.amount, tx.currency)}
          {...usdSecondary(tx.currency, tx.amount_idr, tx.fx_rate, tx.fx_rate_date)}
          amountColor={tx.amount < 0 ? tokens.color.terracotta : tokens.color.green}
          checked={selectedIds.has(tx.id)}
          selectable={selectMode}
          onToggle={() => toggleSelection([tx.id])}
          onEdit={() => {
            setEditingTx(tx);
            setModalOpen(true);
          }}
          onDelete={() => setDeletingTarget({ kind: "single", tx })}
        />
      );
    }

    const { legA, legB } = row;
    if (legB) {
      // Collapsed transfer pair (Component 5) — From = the outgoing
      // (negative) leg, To = the incoming (positive) leg.
      const outgoing = legA.amount < 0 ? legA : legB;
      const incoming = legA.amount < 0 ? legB : legA;
      // USD<->IDR pair (Phase 45 D-09): both real amounts, plus the rate they imply
      // next to the ECB rate the backend stored on the USD leg. No fetch here.
      const usdLeg = [legA, legB].find((l) => l.currency === "USD");
      const idrLeg = [legA, legB].find((l) => (l.currency ?? "IDR") === "IDR");
      const crossPair = usdLeg && idrLeg && usdLeg !== idrLeg;
      const implied = crossPair ? impliedRate(idrLeg.amount, usdLeg.amount) : null;
      const baseMeta = fmtRowDate(legA.date);
      const rateState = usdLeg?.fx_rate != null && usdLeg.fx_rate_date ? "ok" : "none";
      return (
        <LedgerRowShell
          key={legA.id}
          name={`Transfer: ${accountName(outgoing.account_id)} → ${accountName(incoming.account_id)} on ${fmtRowDate(legA.date)}`}
          tint={tokens.color.tintNeutral}
          glyph="⇄"
          primary={`Transfer: ${accountName(outgoing.account_id)} → ${accountName(
            incoming.account_id
          )}`}
          meta={
            crossPair && implied !== null
              ? `${baseMeta} · ${fmtRateCompare(implied, usdLeg.fx_rate, usdLeg.fx_rate_date, rateState)}`
              : baseMeta
          }
          amountText={
            crossPair
              ? fmtAmount(Math.abs(outgoing.amount), outgoing.currency)
              : fmtAmount(Math.abs(legA.amount), legA.currency)
          }
          {...(crossPair
            ? { amountSecondary: `received ${fmtAmount(Math.abs(incoming.amount), incoming.currency)}` }
            : usdSecondary(
                legA.currency,
                legA.amount_idr == null ? null : Math.abs(legA.amount_idr),
                legA.fx_rate,
                legA.fx_rate_date
              ))}
          amountColor={tokens.color.ink}
          checked={selectedIds.has(legA.id) && selectedIds.has(legB.id)}
          selectable={selectMode}
          onToggle={() => toggleSelection([legA.id, legB.id])}
          onEdit={() => {
            setEditingTx(legA);
            setModalOpen(true);
          }}
          onDelete={() => setDeletingTarget({ kind: "pair", id: legA.id })}
        />
      );
    }

    // The other leg sits in an account the viewer can't see: fixed wording, no counter account (D-19).
    if (legA.counter_leg_hidden) {
      const out = legA.amount < 0;
      const label = out ? "Transfer to another account" : "Transfer from another account";
      return (
        <LedgerRowShell
          key={legA.id}
          name={`${label} on ${fmtRowDate(legA.date)}`}
          tint={tokens.color.tintNeutral}
          glyph="⇄"
          primary={label}
          meta={`Transfer · ${fmtRowDate(legA.date)}${addedBy(legA)}`}
          amountText={fmtAmountSigned(legA.amount, legA.currency)}
          {...usdSecondary(legA.currency, legA.amount_idr, legA.fx_rate, legA.fx_rate_date)}
          amountColor={out ? tokens.color.terracotta : tokens.color.green}
          checked={false}
          selectable={selectMode}
          onToggle={() => {}}
          onEdit={() => {}}
          onDelete={() => {}}
          locked={LOCK_TRANSFER}
        />
      );
    }

    // Degraded case — sibling not present in the filtered result set
    // (RESEARCH A3). Render as a normal row with a muted "(transfer)" tag;
    // Edit/Delete still route through the pair-aware locked-modal/confirm
    // path since this is still one leg of a transfer.
    const isIncome = legA.amount >= 0 && !legA.is_transfer;
    const tint = legA.is_transfer
      ? tokens.color.tintNeutral
      : isIncome
      ? tokens.color.tintGreen
      : tokens.color.tintWarm;
    return (
      <LedgerRowShell
        key={legA.id}
        name={`${legA.merchant || legA.category || "Transaction"} (transfer) on ${fmtRowDate(legA.date)}`}
        tint={tint}
        glyph={(legA.category || legA.merchant || "?").slice(0, 1).toUpperCase()}
        primary={
          <>
            {legA.merchant || legA.category || "Transaction"}
            <span style={{ fontSize: "var(--fs-xs, 12px)", color: tokens.color.muted, fontWeight: 400 }}>
              {" "}(transfer)
            </span>
          </>
        }
        meta={`${legA.category || "Uncategorized"} · ${fmtRowDate(legA.date)}`}
        amountText={fmtAmountSigned(legA.amount, legA.currency)}
        {...usdSecondary(legA.currency, legA.amount_idr, legA.fx_rate, legA.fx_rate_date)}
        amountColor={legA.amount < 0 ? tokens.color.terracotta : tokens.color.green}
        checked={selectedIds.has(legA.id)}
        selectable={selectMode}
        onToggle={() => toggleSelection([legA.id])}
        onEdit={() => {
          setEditingTx(legA);
          setModalOpen(true);
        }}
        onDelete={() => setDeletingTarget({ kind: "pair", id: legA.id })}
      />
    );
  }

  // ---- derived: day-group + daily net (Component 3, locked rule) ----------
  const groups = (() => {
    const map = new Map<string, Tx[]>();
    for (const t of txs) {
      const key = localDateKey(t.date);
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(t);
    }
    return Array.from(map.entries()).map(([key, rows]) => ({
      key,
      label: dayLabel(rows[0].date),
      rows,
    }));
  })();

  const filtersActive =
    q !== "" ||
    accountId !== "" ||
    category !== "" ||
    type !== "" ||
    amountMin !== "" ||
    amountMax !== "" ||
    dateFrom !== "" ||
    dateTo !== "" ||
    cashflow ||
    !showTransfers;
  const hasDatePill = dateFrom !== "" || dateTo !== "";
  const datePillText = formatDateRange(dateFrom || undefined, dateTo || undefined);
  const pillStyle: React.CSSProperties = {
    display: "inline-flex",
    alignItems: "center",
    gap: 4,
    minHeight: 32,
    padding: "0 4px 0 12px",
    fontSize: "var(--fs-body, 14px)",
    color: tokens.color.ink,
    background: tokens.color.tintNeutral,
    border: `1px solid ${tokens.color.border2}`,
    borderRadius: tokens.radius.pill,
  };
  const pillX: React.CSSProperties = {
    width: 32,
    height: 32,
    background: "transparent",
    border: "none",
    cursor: "pointer",
    fontSize: 16,
    color: tokens.color.muted3,
  };

  return (
    // section, not div — records.spec.ts locates specific rows via
    // `div:has-text()` (.first()/.last()); a div:page-root would also match
    // any row's text as an ancestor, so every wrapper above row-level uses a
    // non-div tag, leaving each ledger row as the sole matching div.
    <section className="tab-in" style={{ padding: "40px 44px 60px" }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-end",
          marginBottom: 30,
        }}
      >
        <div>
          <h1
            style={{
              fontFamily: tokens.font.serif,
              fontWeight: 400,
              fontSize: "var(--fs-title, 40px)",
              margin: 0,
              letterSpacing: "-.5px",
            }}
          >
            Records
          </h1>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {!selectMode && (
            <button type="button" className="tap44" style={btnGhost} onClick={() => setSelectMode(true)}>
              Select
            </button>
          )}
          <button
            type="button"
            className="tap44"
            style={btnDark}
            onClick={() => {
              setEditingTx(null);
              setModalOpen(true);
            }}
          >
            + Add record
          </button>
        </div>
      </div>

      {error && (
        <div style={{ ...card, color: tokens.color.terracotta }}>{error}</div>
      )}

      {!error && (
        <section className="card-tight" style={{ ...card, marginBottom: "var(--stack, 18px)" }}>
          {!selectMode ? (
            <div
              className="rec-filters"
              data-open={filtersOpen}
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: tokens.space.sm,
                background: tokens.color.sidebar,
                borderRadius: tokens.radius.md,
                padding: "8px 12px",
                marginBottom: tokens.space.md,
              }}
            >
              {/* Visually hidden labels: the filters show placeholders and option text only. */}
              {/* Mid widths: the selects wrap at 150px rather than shrink until their text is cut. */}
              <label htmlFor="rec-q" className="sr-only">Search records</label>
              <input
                id="rec-q"
                style={{ ...input, flex: 2, minWidth: 180 }}
                placeholder="Search merchant or notes…"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
              <button
                type="button"
                className="rec-filter-toggle tap44"
                aria-expanded={filtersOpen}
                aria-controls="rec-account"
                onClick={() => setFiltersOpen((o) => !o)}
                style={{ ...input, display: "none", width: "auto", alignItems: "center", cursor: "pointer" }}
              >
                {activeFilters ? `Filters (${activeFilters})` : "Filters"}
              </button>
              <label htmlFor="rec-account" className="sr-only">Filter by account</label>
              <select
                id="rec-account"
                style={{ ...input, flex: 1, minWidth: 150 }}
                value={accountId}
                onChange={(e) => setAccountId(e.target.value)}
              >
                <option value="">All accounts</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
              <label htmlFor="rec-category" className="sr-only">Filter by category</label>
              <select
                id="rec-category"
                style={{ ...input, flex: 1, minWidth: 150 }}
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                <option value="">All categories</option>
                {category && !categoryOptions.some((o) => o.name === category) && (
                  <option value={category}>{category}</option>
                )}
                {categoryOptions.map((o) => (
                  <option key={o.name} value={o.name}>
                    {`${"  ".repeat(o.depth)}${o.name}`}
                  </option>
                ))}
              </select>
              <label htmlFor="rec-type" className="sr-only">Filter by type</label>
              <select
                id="rec-type"
                style={{ ...input, flex: 1, minWidth: 150 }}
                value={type}
                onChange={(e) => setType(e.target.value)}
              >
                <option value="">All types</option>
                <option value="expense">Expense</option>
                <option value="income">Income</option>
                <option value="transfer">Transfer</option>
              </select>
              <label htmlFor="rec-min" className="sr-only">Minimum amount</label>
              <input
                id="rec-min"
                style={{ ...input, width: 120, flexShrink: 0 }}
                type="number"
                placeholder="Min amount"
                value={amountMin}
                onChange={(e) => setAmountMin(e.target.value)}
              />
              <label htmlFor="rec-max" className="sr-only">Maximum amount</label>
              <input
                id="rec-max"
                style={{ ...input, width: 120, flexShrink: 0 }}
                type="number"
                placeholder="Max amount"
                value={amountMax}
                onChange={(e) => setAmountMax(e.target.value)}
              />
              <label
                className="tap44"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  flexShrink: 0,
                  fontSize: "var(--fs-body, 13px)",
                  color: tokens.color.muted3,
                }}
              >
                <input
                  type="checkbox"
                  checked={showTransfers}
                  onChange={(e) => setShowTransfers(e.target.checked)}
                />
                Show transfers
              </label>
            </div>
          ) : (
            <div
              className="rec-bulk"
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: tokens.space.sm,
                background: tokens.color.sidebar,
                borderRadius: tokens.radius.md,
                padding: "8px 12px",
                marginBottom: tokens.space.md,
              }}
            >
              <button
                type="button"
                className="tap44"
                style={btnGhost}
                onClick={() => setSelectedIds(allSelected ? new Set() : new Set(selectableIds))}
              >
                {allSelected ? "Unselect all" : "Select all"}
              </button>
              <span role="status" style={{ fontSize: "var(--fs-xs, 12px)", fontWeight: 600 }}>
                {selectedIds.size} selected
              </span>
{recatOpen ? (
                <>
                  <label htmlFor="rec-recat" className="sr-only">Category for the selected records</label>
                  <select
                    id="rec-recat"
                    className="rec-bulk-select"
                    style={{ ...input, width: 160, marginLeft: "auto" }}
                    value={recatCategory}
                    onChange={(e) => setRecatCategory(e.target.value)}
                    autoFocus
                  >
                    {categoryOptions.map((o) => (
                      <option key={o.name} value={o.name}>
                        {`${"  ".repeat(o.depth)}${o.name}`}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="tap44"
                    style={selectedIds.size === 0 ? { ...btn, opacity: 0.5, cursor: "not-allowed" } : btn}
                    disabled={selectedIds.size === 0}
                    onClick={doBulkRecategorize}
                  >
                    Apply
                  </button>
                  <button type="button" className="tap44" style={btnGhost} onClick={() => setRecatOpen(false)}>
                    Cancel
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="tap44"
                  style={
                    selectedIds.size === 0
                      ? { ...btn, opacity: 0.5, cursor: "not-allowed", marginLeft: "auto" }
                      : { ...btn, marginLeft: "auto" }
                  }
                  disabled={selectedIds.size === 0}
                  onClick={() => setRecatOpen(true)}
                >
                  Recategorize
                </button>
              )}
              <button
                type="button"
                className="tap44"
                style={selectedIds.size === 0 ? { ...dangerBtn, opacity: 0.5, cursor: "not-allowed" } : dangerBtn}
                disabled={selectedIds.size === 0}
                onClick={() => setBulkDeleteOpen(true)}
              >
                Delete
              </button>
              <button type="button" className="tap44" style={btnGhost} onClick={endSelectMode}>
                Done
              </button>
            </div>
          )}

          {(hasDatePill || cashflow) && (
            <div
              role="group"
              aria-label="Active filters"
              style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 16 }}
            >
              {hasDatePill && (
                <span style={pillStyle} data-testid="records-pill-dates">
                  {datePillText}
                  <button
                    type="button"
                    className="coarse-tap"
                    style={pillX}
                    aria-label={`Remove date filter: ${datePillText}`}
                    onClick={() => {
                      setDateFrom("");
                      setDateTo("");
                    }}
                  >
                    <span aria-hidden="true">×</span>
                  </button>
                </span>
              )}
              {cashflow && (
                <span
                  style={pillStyle}
                  data-testid="records-pill-cashflow"
                  title="Excludes transfers and investment accounts, so the rows match the number monai quoted."
                >
                  Cash-flow only
                  <button
                    type="button"
                    className="coarse-tap"
                    style={pillX}
                    aria-label="Remove cash-flow filter"
                    onClick={() => setCashflow(false)}
                  >
                    <span aria-hidden="true">×</span>
                  </button>
                </span>
              )}
            </div>
          )}

          {bulkError && (
            <div style={{ color: tokens.color.terracotta, fontSize: "var(--fs-xs, 12px)", marginBottom: tokens.space.sm }}>
              {bulkError}
            </div>
          )}
          {skipNote && (
            <div style={{ color: tokens.color.muted, fontSize: "var(--fs-xs, 12px)", marginBottom: tokens.space.sm }}>
              {skipNote}
            </div>
          )}

          {loading && txs.length === 0 ? (
            <Skeleton label="Loading your records" style={{ paddingTop: 10 }}>
              <div style={{ display: "flex", justifyContent: "space-between", padding: "10px 0 6px" }}>
                <Bone w={90} h={12} />
                <Bone w={80} h={12} />
              </div>
              {[0, 1, 2, 3, 4, 5].map((i) => (
                <div
                  key={i}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 12,
                    padding: "10px 0",
                    borderTop: `1px solid ${tokens.color.borderInner}`,
                  }}
                >
                  <Bone w={32} h={32} r={10} />
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <Bone w={110 + i * 12} h={12} />
                    <Bone w={80} h={10} />
                  </div>
                  <div style={{ marginLeft: "auto" }}>
                    <Bone w={80} h={12} />
                  </div>
                </div>
              ))}
            </Skeleton>
          ) : txs.length === 0 ? (
            <div style={{ paddingTop: 10 }}>
              <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 6 }}>
                {filtersActive ? "No records match these filters." : "No records yet."}
              </div>
              <div style={{ color: tokens.color.muted, fontSize: "var(--fs-body, 14px)" }}>
                {filtersActive
                  ? "Try widening your search or clearing a filter."
                  : "Add your first record to start building your history."}
              </div>
            </div>
          ) : (
            <div className="fade-in">
              {groups.map((g, idx) => {
                const dayRows = g.rows.filter((r) => r.transfer_pair_id == null);
                const { total: net, unconverted } = sumIdr(dayRows);
                return (
                  <section key={g.key}>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        padding: "10px 0 6px",
                        borderTop: idx === 0 ? "none" : `1px solid ${tokens.color.border}`,
                      }}
                    >
                      <span style={{ fontSize: "var(--fs-xs, 12px)", fontWeight: 600 }}>{g.label}</span>
                      <span
                        style={{
                          fontSize: "var(--fs-xs, 12px)",
                          fontWeight: 600,
                          fontVariantNumeric: "tabular-nums",
                          color: net >= 0 ? tokens.color.green : tokens.color.terracotta,
                        }}
                      >
                        Net {unconverted > 0 && unconverted === dayRows.length ? "–" : fmtAmountSigned(net, "IDR")}
                        {unconverted > 0 && (
                          <span style={{ fontSize: "var(--fs-xs, 12px)", fontWeight: 400, color: tokens.color.terracottaText }}>
                            {" · "}
                            {unconverted} unconverted
                          </span>
                        )}
                      </span>
                    </div>
                    {collapseTransferPairs(g.rows).map((row) => ledgerRowFor(row))}
                  </section>
                );
              })}
              {hasMore && (
                <div style={{ textAlign: "center", marginTop: 14 }}>
                  {/* Disabled while loading: paging mid-refetch would discard the refetch. */}
                  <button type="button" className="tap44" style={btn} disabled={loading} onClick={() => load(false)}>
                    Load 100 more
                  </button>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {modalOpen && (
        <TransactionModal
          editingTx={editingTx}
          accounts={accounts}
          onClose={() => {
            setModalOpen(false);
            setEditingTx(null);
          }}
          onSaved={refresh}
          onStale={() => {
            setModalOpen(false);
            setEditingTx(null);
            setDeleteError(GONE);
            refresh();
          }}
        />
      )}

      {deletingTarget && (
        <ConfirmDialog
          message={
            deletingTarget.kind === "single"
              ? "Delete this transaction? This can't be undone."
              : "Delete this transfer? Both linked records will be removed. This can't be undone."
          }
          confirmLabel="Delete"
          onCancel={() => setDeletingTarget(null)}
          onConfirm={confirmDelete}
        />
      )}
      {deleteError && (
        <div role="alert" style={{ color: tokens.color.terracotta, fontSize: "var(--fs-xs, 12px)", marginTop: 8 }}>
          {deleteError}
        </div>
      )}

      {bulkDeleteOpen && (
        <ConfirmDialog
          message={`Delete ${selectedIds.size} records? Transfer pairs are deleted together. This can't be undone.`}
          confirmLabel="Delete"
          onCancel={() => setBulkDeleteOpen(false)}
          onConfirm={doBulkDelete}
        />
      )}
    </section>
  );
}
