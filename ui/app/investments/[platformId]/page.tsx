"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { tokens, card, btnDark } from "../../styles";
import HoldingModal from "../HoldingModal";
import { BondLine, CouponSchedule } from "../BondLine";
import type { BondInfo } from "../../lib/bond";
import { extractDetail } from "../../lib/api";
import { fmtAmount, fmtAmountSigned, fmtUsdPrice, rateHover } from "../../lib/money";
import RowMenu from "../../components/RowMenu";
import Skeleton, { Bone } from "../../components/Skeleton";
import type { PlatformOption } from "../page";

// ---------------------------------------------------------------------------
// Platform detail — drill into one platform's PnL and buy/sell history
// (PLAT-01, D-08). Composition only: reuses the money/qty/badge/pnl helpers
// and segmented-control + stat-card markup already established in
// investments/page.tsx and TransactionModal.tsx (those helpers aren't
// exported, so they're copied verbatim here rather than imported).
// Fetches GET /api/platforms/{id}/detail + GET /api/portfolio-events?platform_id=
// in parallel on mount, mirroring investments/page.tsx's load().
// ---------------------------------------------------------------------------

type PlatformDetailHolding = {
  id: number;
  ticker: string;
  currency?: string | null; // absent means IDR
  asset_type: string | null;
  quantity: number;
  avg_cost: number;
  current_price: number | null;
  current_value: number | null;
  unrealized_pnl: number | null;
  realized_pnl: number;
  bond?: BondInfo | null; // asset_type 'bond' only (quick 261117-rw1)
  // USD positions only (quick 261108-d2c); all null when no USD rate exists.
  usd_avg_cost?: number | null;
  usd_current_price?: number | null;
  usd_current_value?: number | null;
  usd_unrealized_pnl?: number | null;
  usd_rate?: number | null;
  usd_rate_date?: string | null;
};

type PlatformDetail = {
  platform_id: number;
  platform_name: string;
  kind: string | null;
  subtotal: number;
  holdings: PlatformDetailHolding[];
  // Realized P&L of positions closed on this platform (absent in old mocks).
  closed_realized_pnl?: number;
};

type PortfolioEvent = {
  id: number;
  date: string;
  ticker: string;
  event_type: string;
  quantity: number;
  price: number;
  transaction_id: number | null;
  cash_amount: number | null;
  currency?: string | null; // absent means IDR
  fee?: number | null; // quick 261108-gdf: coin units for "coin", the position's currency for "cash"
  fee_kind?: string | null;
  filled_quantity?: number | null; // stored quantity with a coin fee added back (buy) / taken off (sell)
};

const EDITABLE_SIDES = ["buy", "sell", "dividend"];

const fmtPlain = (n: number) =>
  new Intl.NumberFormat("en-US").format(Math.round(n));
// A USD unit price can be a fraction of a cent: keep its digits (up to 12).
const fmtEventPrice = (e: { price: number; currency?: string | null }) =>
  e.currency === "USD" ? fmtUsdPrice(e.price) : fmtPlain(e.price);
const fmtSigned = (n: number) =>
  new Intl.NumberFormat("en-US", { signDisplay: "always" }).format(
    Math.round(n)
  );

// Green for gains, terracotta for losses — copied verbatim from
// investments/page.tsx's pnlColor().
const pnlColor = (n: number) =>
  n >= 0 ? tokens.color.green : tokens.color.terracotta;

// Quantity precision: up to 8dp for crypto, 2 for stocks/funds, trim zeros —
// copied verbatim from investments/page.tsx's fmtQty().
function fmtQty(n: number, assetType: string | null): string {
  const dp = assetType === "crypto" ? 8 : 2;
  return n
    .toLocaleString("en-US", { maximumFractionDigits: dp })
    .replace(/\.?0+$/, (m) => (m.includes(".") ? "" : m));
}

// Deterministic badge color per ticker — copied verbatim from
// investments/page.tsx's badgeColor().
// Sage lightened from #5a8f73 (ink 4.34:1) to #6fa287 (ink 5.56:1); every fill + text pair is >= 4.5:1.
const BADGE_COLORS = ["#d8b26a", "#6fa287", "#2f6f4f", "#8fae9c", "#b5503f"];
const badgeColor = (t: string) => {
  let h = 0;
  for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) >>> 0;
  return BADGE_COLORS[h % BADGE_COLORS.length];
};
// Fills where ink text out-contrasts white.
const BADGE_INK = new Set<string>([tokens.color.gold, "#6fa287", tokens.color.sageLight]);

// event_type -> Title-cased label + Color-table-mapped hue (green
// buy/deposit, terracotta sell/withdrawal, ink otherwise).
const SIDE_LABELS: Record<string, string> = {
  buy: "Buy",
  sell: "Sell",
  deposit: "Deposit",
  withdrawal: "Withdrawal",
  dividend: "Dividend",
};
function sideLabel(eventType: string): string {
  return (
    SIDE_LABELS[eventType] ??
    eventType.charAt(0).toUpperCase() + eventType.slice(1)
  );
}
function sideColor(eventType: string): string {
  if (eventType === "buy" || eventType === "deposit") return tokens.color.green;
  if (eventType === "sell" || eventType === "withdrawal")
    return tokens.color.terracotta;
  return tokens.color.ink;
}

const muted = tokens.color.muted3;

// USD figure on top, the IDR figure in small muted text underneath.
const withIdr = (primary: string, idrText: string, title?: string) => (
  <>
    <span style={{ display: "block" }}>{primary}</span>
    <span style={{ display: "block", fontSize: "var(--fs-xs, 12px)", color: muted }} title={title}>
      {idrText}
    </span>
  </>
);

type Tab = "pnl" | "buysell";
const TABS: { key: Tab; label: string }[] = [
  { key: "pnl", label: "PnL" },
  { key: "buysell", label: "Buy & Sell" },
];

export default function PlatformDetailPage() {
  const params = useParams();
  const platformId = params.platformId as string;

  const [detail, setDetail] = useState<PlatformDetail | null>(null);
  const [events, setEvents] = useState<PortfolioEvent[]>([]);
  const [platformOptions, setPlatformOptions] = useState<PlatformOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("pnl");
  const [showLogEvent, setShowLogEvent] = useState(false);
  const [editingEvent, setEditingEvent] = useState<PortfolioEvent | null>(null);
  // Per-invocation sequence token (CR-01): one flag per request, never one
  // shared boolean. A stale load() (older platformId, or an in-flight load
  // superseded by an onSaved refetch) fails isStale() and never touches state.
  const loadSeq = useRef(0);

  // silent: skip the full-page loading skeleton swap (WR-07) — used by the
  // post-write onSaved refetch so a successful save doesn't blank the page and
  // unmount the modal mid-flight.
  async function deleteEvent(e: PortfolioEvent) {
    const msg =
      `Delete this ${e.event_type} of ${e.ticker} on ${e.date}?` +
      (e.transaction_id != null ? " The linked cash transaction will also be deleted." : "");
    if (!window.confirm(msg)) return;
    try {
      const r = await fetch(`/api/portfolio-events/${e.id}`, { method: "DELETE" });
      if (r.ok) load({ silent: true });
      else window.alert("Couldn't delete event: " + (await extractDetail(r)));
    } catch (err) {
      window.alert("Couldn't delete event: " + (err instanceof Error ? err.message : "Network error"));
    }
  }

  async function load(opts?: { silent?: boolean }) {
    const seq = ++loadSeq.current;
    const isStale = () => seq !== loadSeq.current;
    if (!opts?.silent) setLoading(true);
    setNotFound(false);
    setError(null);
    try {
      const [dRes, eRes] = await Promise.all([
        fetch(`/api/platforms/${platformId}/detail`),
        fetch(`/api/portfolio-events?platform_id=${platformId}`),
      ]);
      if (dRes.status === 404) {
        if (!isStale()) setNotFound(true);
        return;
      }
      if (!dRes.ok || !eRes.ok) throw new Error("fetch failed");
      const d = await dRes.json();
      const e = await eRes.json();
      if (!isStale()) {
        setDetail(d);
        setEvents(e);
      }
    } catch {
      if (!isStale())
        setError(
          "Couldn't load this platform. Check the backend is running and reload the page."
        );
    } finally {
      if (!isStale() && !opts?.silent) setLoading(false);
    }

    // Platform list for HoldingModal's Platform <select> (Task 3) — kept out
    // of the required Promise.all above so an unrelated failure here never
    // blocks/breaks the platform detail view itself.
    try {
      const pRes = await fetch(`/api/platforms`);
      if (pRes.ok) {
        const p: { id: number; name: string; currency?: string }[] = await pRes.json();
        if (!isStale()) {
          setPlatformOptions(p.map((pl) => ({ id: pl.id, name: pl.name, currency: pl.currency })));
        }
      }
    } catch {
      // HoldingModal just shows an empty Platform select; not a blocking error.
    }
  }

  useEffect(() => {
    load();
    return () => {
      // invalidate any in-flight load() from the previous platformId
      loadSeq.current++;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [platformId]);

  // The layout's "Investments · monai" names every platform tab alike (F009).
  const platformName = detail?.platform_name;
  useEffect(() => {
    if (platformName) document.title = `${platformName} · monai`;
  }, [platformName]);

  // Platform-wide totals — sum of each holding's own realized/unrealized.
  const totalRealized =
    (detail?.holdings.reduce((a, h) => a + h.realized_pnl, 0) ?? 0) +
    (detail?.closed_realized_pnl ?? 0);
  const totalUnrealized =
    detail?.holdings.reduce((a, h) => a + (h.unrealized_pnl ?? 0), 0) ?? 0;

  // Events carry no asset type: use the holding's. One with no holding row left
  // keeps up to 8 decimals, so nothing is rounded away.
  const eventAssetType = (ticker: string) => {
    const h = detail?.holdings.find((x) => x.ticker === ticker);
    return h ? h.asset_type : "crypto";
  };

  const backLink = (
    <Link
      href="/investments"
      className="tap44"
      style={{
        fontSize: "var(--fs-xs, 12px)",
        color: tokens.color.muted3,
        marginBottom: 12,
        display: "inline-block",
        textDecoration: "none",
      }}
    >
      ← Investments
    </Link>
  );

  return (
    <div className="tab-in" style={{ padding: "40px 44px 60px" }}>
      {backLink}

      {loading ? (
        <Skeleton label="Loading platform">
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 16,
              marginBottom: 28,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <Bone w={70} h={12} />
              <Bone w={220} h={40} />
            </div>
            <Bone w={110} h={36} r={999} />
          </div>
          <div style={{ marginBottom: "var(--stack, 18px)" }}>
            <Bone w={280} h={44} r={12} />
          </div>
          <div style={card}>
            <Bone w="100%" h={12} />
            {[0, 1, 2, 3].map((i) => (
              <div
                key={i}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  padding: "12px 0",
                  borderTop: `1px solid ${tokens.color.borderInner}`,
                }}
              >
                <Bone w={90} h={14} />
                <div style={{ display: "flex", gap: 14 }}>
                  <Bone w={60} h={12} />
                  <Bone w={80} h={12} />
                  <Bone w={70} h={12} />
                </div>
              </div>
            ))}
          </div>
        </Skeleton>
      ) : notFound ? (
        <div style={{ ...card, color: tokens.color.terracotta }}>
          Platform not found. It may have been deleted.
        </div>
      ) : error || !detail ? (
        <div style={{ ...card, color: tokens.color.terracotta }}>
          {error ??
            "Couldn't load this platform. Check the backend is running and reload the page."}
        </div>
      ) : (
        <div className="fade-in">
          <div
            style={{
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "space-between",
              gap: 16,
              marginBottom: 28,
            }}
          >
            <div>
              {/* The kind sits beside the h1, not inside it, so the heading reads as the name alone (F008). */}
              <div style={{ display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
                <h1
                  style={{
                    fontFamily: tokens.font.serif,
                    fontWeight: 400,
                    fontSize: "var(--fs-title, 40px)",
                    margin: 0,
                    letterSpacing: "-.5px",
                  }}
                >
                  {detail.platform_name}
                </h1>
                {detail.kind && (
                  <span
                    style={{
                      fontSize: "var(--fs-xs, 12px)",
                      color: muted,
                      fontFamily: tokens.font.sans,
                    }}
                  >
                    {detail.kind}
                  </span>
                )}
              </div>
            </div>
          </div>

          <div
            className="plat-stats"
            style={{
              display: "grid",
              gridTemplateColumns:
                "repeat(auto-fit, minmax(min(100%, 200px), 1fr))",
              gap: 18,
              marginBottom: "var(--stack, 18px)",
            }}
          >
            <div style={statCard}>
              <div style={statLabel}>Subtotal</div>
              <div style={statValue}>{fmtPlain(detail.subtotal)}</div>
            </div>
            <div style={statCard}>
              <div style={statLabel}>Realized</div>
              <div style={{ ...statValue, color: pnlColor(totalRealized) }}>
                {fmtSigned(totalRealized)}
              </div>
            </div>
            <div style={statCard}>
              <div style={statLabel}>Unrealized</div>
              <div style={{ ...statValue, color: pnlColor(totalUnrealized) }}>
                {fmtSigned(totalUnrealized)}
              </div>
            </div>
          </div>

          {/* Segmented control (Component 10) — copied verbatim from
              TransactionModal.tsx's segmented control markup. Phone size comes
              from the shared .pill-track/.pill-btn, like Settings' provider toggle. */}
          <div
            className="pill-track"
            style={{
              display: "inline-flex",
              background: tokens.color.sidebar,
              border: `1px solid ${tokens.color.border2}`,
              borderRadius: 12,
              padding: 4,
              marginBottom: "var(--stack, 18px)",
            }}
          >
            {TABS.map((t) => {
              const active = tab === t.key;
              return (
                <button
                  key={t.key}
                  type="button"
                  className="pill-btn"
                  aria-pressed={active}
                  onClick={() => setTab(t.key)}
                  style={{
                    border: "none",
                    borderRadius: 9,
                    padding: "8px 18px",
                    fontSize: "var(--fs-pill, 14px)",
                    minHeight: "var(--pill-h, 0px)",
                    fontWeight: active ? 600 : 500,
                    cursor: "pointer",
                    color: active ? tokens.color.ink : tokens.color.muted3,
                    background: active ? "#fff" : "transparent",
                    boxShadow: active ? "0 1px 2px rgba(40,34,24,.12)" : "none",
                    transition: "background-color .2s ease, color .2s ease, box-shadow .2s ease",
                  }}
                >
                  {t.label}
                </button>
              );
            })}
          </div>

          {tab === "buysell" && (
            <div style={{ marginBottom: 14 }}>
              <button
                type="button"
                className="tap44"
                style={btnDark}
                onClick={() => setShowLogEvent(true)}
              >
                + Log event
              </button>
            </div>
          )}

          <div className="plat-table card-tight" style={card}>
            {tab === "pnl" ? (
              detail.holdings.length === 0 ? (
                <p style={{ fontSize: "var(--fs-body, 14px)", color: muted, margin: 0 }}>
                  No holdings on this platform yet.
                </p>
              ) : (
                <>
                  <div className="plat-head" style={tableHeaderRow}>
                    <span style={{ flex: 1.4 }}>Ticker</span>
                    <span style={{ flex: 1, textAlign: "right" }}>Qty</span>
                    <span style={{ flex: 1.2, textAlign: "right" }}>
                      Avg cost
                    </span>
                    <span style={{ flex: 1.2, textAlign: "right" }}>Price</span>
                    <span style={{ flex: 1.2, textAlign: "right" }}>Value</span>
                    <span style={{ flex: 1, textAlign: "right" }}>
                      Realized
                    </span>
                    <span style={{ flex: 1, textAlign: "right" }}>
                      Unrealized
                    </span>
                  </div>
                  {detail.holdings.map((h) => (
                    <div key={h.id} className="plat-row" style={tableRow}>
                      <span
                        style={{
                          flex: 1.4,
                          display: "flex",
                          alignItems: "center",
                          gap: 11,
                          minWidth: 0,
                        }}
                      >
                        <span
                          style={{
                            width: 32,
                            height: 32,
                            borderRadius: 9,
                            background: badgeColor(h.ticker),
                            color: BADGE_INK.has(badgeColor(h.ticker)) ? tokens.color.ink : "#fff",
                            display: "inline-flex",
                            alignItems: "center",
                            justifyContent: "center",
                            fontSize: "var(--fs-xs, 12px)",
                            fontWeight: 700,
                            flexShrink: 0,
                          }}
                        >
                          {h.ticker.slice(0, 4)}
                        </span>
                        <span style={{ minWidth: 0 }}>
                          <span style={{ fontWeight: 500, display: "block" }}>{h.ticker}</span>
                          {h.asset_type === "bond" && h.bond && <BondLine bond={h.bond} />}
                          {h.currency === "USD" && h.usd_rate == null && (
                            <span style={{ display: "block", fontSize: "var(--fs-xs, 12px)", color: muted }}>
                              No USD rate, shown in IDR
                            </span>
                          )}
                        </span>
                      </span>
                      <span
                        style={{
                          flex: 1,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          color: tokens.color.muted3,
                        }}
                      >
                        {fmtQty(h.quantity, h.asset_type)}
                      </span>
                      <span
                        style={{
                          flex: 1.2,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          color: tokens.color.muted3,
                        }}
                      >
                        {h.usd_avg_cost != null
                          ? withIdr(fmtUsdPrice(h.usd_avg_cost, 8), `${fmtPlain(h.avg_cost)} IDR`)
                          : fmtPlain(h.avg_cost)}
                      </span>
                      <span
                        style={{
                          flex: 1.2,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          color: tokens.color.muted3,
                        }}
                      >
                        {h.usd_current_price != null
                          ? withIdr(
                              fmtUsdPrice(h.usd_current_price, 8),
                              `${fmtPlain(h.current_price ?? 0)} IDR`,
                              rateHover(h.usd_rate, h.usd_rate_date)
                            )
                          : h.current_price != null
                            ? fmtPlain(h.current_price)
                            : "–"}
                      </span>
                      <span
                        style={{
                          flex: 1.2,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          fontWeight: 600,
                        }}
                      >
                        {h.usd_current_value != null
                          ? withIdr(
                              fmtAmount(h.usd_current_value, "USD"),
                              `${fmtPlain(h.current_value ?? 0)} IDR`,
                              rateHover(h.usd_rate, h.usd_rate_date)
                            )
                          : h.current_value != null
                            ? fmtPlain(h.current_value)
                            : "–"}
                      </span>
                      <span
                        style={{
                          flex: 1,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          fontWeight: 600,
                          color: pnlColor(h.realized_pnl),
                        }}
                      >
                        {fmtSigned(h.realized_pnl)}
                      </span>
                      <span
                        style={{
                          flex: 1,
                          textAlign: "right",
                          fontVariantNumeric: "tabular-nums",
                          fontWeight: 600,
                          color:
                            h.unrealized_pnl != null
                              ? pnlColor(h.unrealized_pnl)
                              : muted,
                        }}
                      >
                        {h.usd_unrealized_pnl != null
                          ? withIdr(
                              fmtAmountSigned(h.usd_unrealized_pnl, "USD"),
                              `${fmtSigned(h.unrealized_pnl ?? 0)} IDR`
                            )
                          : h.unrealized_pnl != null
                            ? fmtSigned(h.unrealized_pnl)
                            : "–"}
                      </span>
                      <span
                        className="plat-sub"
                        style={{
                          fontSize: "var(--fs-xs, 12px)",
                          color: muted,
                          fontVariantNumeric: "tabular-nums",
                          flexBasis: "100%",
                        }}
                      >
                        {fmtQty(h.quantity, h.asset_type)} ×{" "}
                        {h.usd_avg_cost != null ? fmtUsdPrice(h.usd_avg_cost, 8) : fmtPlain(h.avg_cost)}
                      </span>
                    </div>
                  ))}
                </>
              )
            ) : events.length === 0 ? (
              <p style={{ fontSize: "var(--fs-body, 14px)", color: muted, margin: 0 }}>
                No buy/sell history on this platform yet.
              </p>
            ) : (
              <>
                <div className="plat-head" style={tableHeaderRow}>
                  <span style={{ flex: 1.2 }}>Date</span>
                  <span style={{ flex: 1 }}>Ticker</span>
                  <span style={{ flex: 1 }}>Side</span>
                  <span style={{ flex: 1, textAlign: "right" }}>Qty</span>
                  <span style={{ flex: 1.2, textAlign: "right" }}>Price</span>
                  <span style={{ flex: 1.2, textAlign: "right" }} />
                </div>
                {events.map((e) => (
                  <div key={e.id} className="plat-ev" style={tableRow}>
                    <span
                      style={{
                        flex: 1.2,
                        color: tokens.color.muted3,
                      }}
                    >
                      {new Date(e.date).toLocaleDateString()}
                    </span>
                    <span
                      style={{
                        flex: 1,
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                      }}
                    >
                      <span
                        aria-hidden="true"
                        style={{
                          width: 24,
                          height: 24,
                          borderRadius: 7,
                          background: badgeColor(e.ticker),
                          color: BADGE_INK.has(badgeColor(e.ticker)) ? tokens.color.ink : "#fff",
                          display: "inline-flex",
                          alignItems: "center",
                          justifyContent: "center",
                          fontSize: 9,
                          fontWeight: 700,
                          flexShrink: 0,
                        }}
                      >
                        {e.ticker.slice(0, 4)}
                      </span>
                      {e.ticker}
                    </span>
                    <span
                      style={{ flex: 1, fontWeight: 600, color: sideColor(e.event_type) }}
                    >
                      {sideLabel(e.event_type)}
                    </span>
                    <span
                      style={{
                        flex: 1,
                        textAlign: "right",
                        fontVariantNumeric: "tabular-nums",
                        color: tokens.color.muted3,
                      }}
                    >
                      {fmtQty(e.quantity, eventAssetType(e.ticker))}
                      {e.fee ? (
                        <span style={{ display: "block", fontSize: "var(--fs-xs, 12px)" }}>
                          {e.fee_kind === "coin"
                            ? `fee ${fmtQty(e.fee, "crypto")} ${e.ticker}`
                            : `fee ${e.currency === "USD" ? fmtUsdPrice(e.fee) : `${fmtAmount(e.fee)} IDR`}`}
                        </span>
                      ) : null}
                    </span>
                    <span
                      style={{
                        flex: 1.2,
                        textAlign: "right",
                        fontVariantNumeric: "tabular-nums",
                      }}
                    >
                      {fmtEventPrice(e)}
                    </span>
                    <span
                      style={{
                        flex: 1.2,
                        display: "flex",
                        justifyContent: "flex-end",
                        gap: 10,
                      }}
                    >
                      {EDITABLE_SIDES.includes(e.event_type) && (
                        <RowMenu
                          label={`Event options: ${e.event_type} of ${e.ticker} on ${e.date}`}
                          items={[
                            { label: "Edit", onSelect: () => setEditingEvent(e) },
                            { label: "Delete", destructive: true, onSelect: () => deleteEvent(e) },
                          ]}
                        />
                      )}
                    </span>
                  </div>
                ))}
              </>
            )}
          </div>

          {detail.holdings
            .filter((h) => h.asset_type === "bond" && h.bond?.rate != null)
            .map((h) => (
              <CouponSchedule
                key={h.id}
                ticker={h.ticker}
                bond={h.bond as BondInfo}
                quantity={h.quantity}
                events={events}
              />
            ))}

          {editingEvent && (
            <HoldingModal
              platforms={
                platformOptions.length > 0
                  ? platformOptions
                  : [{ id: Number(platformId), name: detail.platform_name }]
              }
              defaultPlatformId={Number(platformId)}
              positions={detail.holdings.map((h) => ({
                ticker: h.ticker,
                platformId: Number(platformId),
                currency: h.currency ?? "IDR",
                quantity: h.quantity,
              }))}
              editEvent={{
                ...editingEvent,
                // LOAD-BEARING: the PUT quantity is the FILLED quantity; sending the
                // stored one back would apply a coin fee a second time.
                quantity: editingEvent.filled_quantity ?? editingEvent.quantity,
                event_type: editingEvent.event_type as "buy" | "sell" | "dividend",
              }}
              onClose={() => setEditingEvent(null)}
              onSaved={() => load({ silent: true })}
            />
          )}
          {showLogEvent && (
            <HoldingModal
              platforms={
                platformOptions.length > 0
                  ? platformOptions
                  : // WR-06: the /api/platforms fetch is best-effort — if it
                    // failed, fall back to the platform we already know so
                    // event logging isn't disabled on its own detail page.
                    [{ id: Number(platformId), name: detail.platform_name }]
              }
              defaultPlatformId={Number(platformId)}
              positions={detail.holdings.map((h) => ({
                ticker: h.ticker,
                platformId: Number(platformId),
                currency: h.currency ?? "IDR",
                quantity: h.quantity,
              }))}
              onClose={() => setShowLogEvent(false)}
              onSaved={() => load({ silent: true })}
            />
          )}
        </div>
      )}
    </div>
  );
}

const statCard: React.CSSProperties = {
  background: tokens.color.card,
  border: `1px solid ${tokens.color.border}`,
  borderRadius: 16,
  padding: "20px 22px",
};
const statLabel: React.CSSProperties = {
  fontSize: "var(--fs-body, 13px)",
  color: tokens.color.muted3,
  marginBottom: 8,
};
const statValue: React.CSSProperties = {
  fontSize: 28,
  fontWeight: 600,
  fontVariantNumeric: "tabular-nums",
};
const tableHeaderRow: React.CSSProperties = {
  display: "flex",
  fontSize: "var(--fs-xs, 12px)",
  color: tokens.color.muted3,
  padding: "8px 0",
  borderBottom: `1px solid ${tokens.color.borderInner}`,
};
const tableRow: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  fontSize: "var(--fs-body, 14px)",
  padding: "13px 0",
  borderTop: `1px solid ${tokens.color.borderInner}`,
};
