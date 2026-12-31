"use client";

import { useEffect, useState } from "react";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  ReferenceLine,
  ResponsiveContainer,
} from "recharts";

import { tokens, card } from "../../styles";
import Pills from "../../components/Pills";
import Skeleton, { DrawLine } from "../../components/Skeleton";
import HeroChange from "../../components/HeroChange";
import { useHideAmounts } from "../../components/HideAmounts";
import {
  visibleRows,
  toPlotPoints,
  tooltipLines,
  seamMonth,
  monthLabel,
  RANGE_MONTHS,
  type Range,
  type Mode,
  type NetWorthRow,
  type PlotPoint,
} from "./netWorthTrendHelpers";

// ---------------------------------------------------------------------------
// Net worth trend card (Phase 23 Plan 02). A separate card from TrendChart
// (D-01) — TrendChart is a fixed 6-month income/expense view; this card owns
// a decades-scale range selector and a Total/Split toggle that don't compose
// with TrendChart's two hidden Y-axes, so it's built and mounted standalone.
//
// The Tooltip below sets `filterNull={false}`. recharts 3.9.2's
// TooltipBoundingBox sets `visibility: hidden` whenever the payload is empty
// after `filterNull`, and the default `filterNull` is true — so hovering a
// gapped (null-valued) month would otherwise hide the tooltip entirely.
// `filterNull={false}` keeps the null-valued payload entry, and its
// `.payload` is still the full plot point, so NetWorthTooltip can render the
// D-09 "No data (reason)" text on a gap month (a planning correction to
// 23-RESEARCH.md Pitfall 1's mouse-index workaround, which doesn't hold on
// this installed version).
//
// Every Line below sets `isAnimationActive={!hidden}`. The automated
// browser pane reports `visibilityState: hidden` and never fires
// requestAnimationFrame, so a rAF-gated line-draw animation would look blank
// there (23-RESEARCH Pitfall 2) even though it renders fine on a real reload.
//
// Phase 23.1: the at-cost Lines (`totalAtCost`/`investmentAtCost`) render
// conditionally, only when at least one plot point has a non-null value for
// that dataKey — an always-empty series would still count toward recharts'
// line total, breaking the Phase 23 e2e line-count contract. The seam
// `ReferenceLine` implements 23.1 D-02: it marks the switch from money-deposited
// to market-value history instead of silently smoothing it. The explanatory
// captions were removed at 23.1 UAT (user request); the tooltip's "(at cost)"
// suffix still flags deposits-basis months.
// ---------------------------------------------------------------------------

const LOAD_ERROR =
  "Couldn't load net worth history. Check the backend is running and reload the page.";

const RANGE_OPTIONS: { value: Range; label: string }[] = [
  { value: "1Y", label: "1Y" },
  { value: "3Y", label: "3Y" },
  { value: "All", label: "All" },
];

const MODE_OPTIONS: { value: Mode; label: string }[] = [
  { value: "total", label: "Total" },
  { value: "split", label: "Split" },
];

function NetWorthTooltip({
  mode,
  newestMonth,
  active,
  payload,
}: {
  mode: Mode;
  newestMonth?: string;
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: unknown }>;
}) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0]?.payload as PlotPoint | undefined;
  if (!point) return null;

  const lines = tooltipLines(point.row, mode, point.month === newestMonth);

  return (
    <div
      style={{
        background: tokens.color.card,
        border: `1px solid ${tokens.color.border2}`,
        borderRadius: 10,
        fontSize: "var(--fs-xs, 12px)",
        color: tokens.color.text,
        padding: "8px 10px",
        lineHeight: 1.5,
      }}
    >
      {lines.map((line, i) => (
        <div key={i} style={i === 0 ? { fontWeight: 600 } : undefined}>
          {line}
        </div>
      ))}
    </div>
  );
}

// `hero` draws the chart inside the dark net worth card on Cashflow: `header`
// (the label and total) sits left of the pills, the chart is shorter and the
// lines use the on-ink colours. The default is the standalone light card.
// `header` gets the range's change line (first to last plotted total) to place
// under the total; it is null until two months plot.
export default function NetWorthTrendChart({
  hero = false,
  header,
}: {
  hero?: boolean;
  header?: (change: React.ReactNode) => React.ReactNode;
}) {
  // Hide amounts drops the tooltip, which would show the totals.
  const [hideAmounts] = useHideAmounts();
  const [range, setRange] = useState<Range>("1Y");
  const [mode, setMode] = useState<Mode>("total");
  const [cache, setCache] = useState<Partial<Record<Range, { rows: NetWorthRow[]; notes: string[] }>>>({});
  const [error, setError] = useState<string | null>(null);

  // The Cashflow page has no writes of its own (CSV import lives in Settings),
  // so this cache only needs to last for the page's mount.
  useEffect(() => {
    if (cache[range]) return;
    setError(null);
    fetch(`/api/cashflow/networth-history?months=${RANGE_MONTHS[range]}`)
      .then(async (res) => {
        if (!res.ok) {
          setError(LOAD_ERROR);
          return;
        }
        const data = await res.json();
        setCache((c) => ({ ...c, [range]: { rows: data.rows, notes: data.notes ?? [] } }));
      })
      .catch(() => setError(LOAD_ERROR));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range]);

  const rows = cache[range]?.rows;
  const notes = cache[range]?.notes ?? [];
  const shown = rows ? visibleRows(rows, range) : [];
  const points = toPlotPoints(shown);
  const seam = rows ? seamMonth(rows) : null;
  const showSeam = seam !== null && shown.some((r) => r.month === seam);
  const hasTotalAtCost = points.some((p) => p.totalAtCost !== null);
  const hasInvestmentAtCost = points.some((p) => p.investmentAtCost !== null);
  const plotted = points.filter((p) => p.total !== null);
  const change =
    plotted.length >= 2 ? (
      <HeroChange
        from={plotted[0].total!}
        to={plotted[plotted.length - 1].total!}
        since={monthLabel(plotted[0].month)}
      />
    ) : null;
  const newestMonth = rows && rows.length > 0 ? rows[rows.length - 1].month : undefined;
  const totalStroke = hero ? tokens.color.chipGreenText : tokens.color.ink;
  const liquidStroke = hero ? tokens.color.chipGreenText : tokens.color.green;
  const tickFill = hero ? tokens.color.inkTextMuted : tokens.color.muted2;
  const chartHeight = hero ? 120 : 170;
  // Lines draw in like the 6-month chart's, except in a hidden tab (the
  // automated browser pane), where rAF never fires and they would stay blank.
  const hidden = typeof document !== "undefined" && document.visibilityState === "hidden";

  return (
    <section
      aria-label="Net worth trend"
      style={hero ? { display: "flex", flexDirection: "column", height: "100%", containerType: "inline-size", containerName: "hero" } : card}
    >
      <div
        // Hero: .hero-head puts the pills beside the total, under it in a narrow card (globals.css).
        className={hero ? "hero-head" : undefined}
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: hero ? "flex-start" : "center",
          // Wrap, so in a narrow card the pills drop below the title instead
          // of running past the card's edge.
          flexWrap: hero ? undefined : "wrap",
          gap: hero ? "10px 16px" : 16,
          marginBottom: 6,
        }}
      >
        {hero ? header?.(change) : <div style={{ fontSize: "var(--fs-h3, 14px)", fontWeight: 600 }}>Net worth trend</div>}
        <div className={hero ? "hero-pills" : undefined} style={hero ? undefined : { display: "flex", flexWrap: "wrap", gap: 10 }}>
          <Pills options={RANGE_OPTIONS} value={range} onChange={setRange} dark={hero} />
          <Pills options={MODE_OPTIONS} value={mode} onChange={setMode} dark={hero} />
        </div>
      </div>

      {mode === "split" && (
        <div
          style={{
            display: "flex",
            gap: 16,
            fontSize: "var(--fs-xs, 12px)",
            color: tokens.color.muted,
            marginTop: 8,
          }}
        >
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span
              style={{
                width: 14,
                height: 2,
                background: liquidStroke,
                display: "inline-block",
              }}
            />
            Liquid
          </span>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span
              style={{
                width: 14,
                height: 2,
                background: tokens.color.gold,
                display: "inline-block",
              }}
            />
            Investment
          </span>
        </div>
      )}

      {!rows && error ? (
        <div
          style={{
            fontSize: "var(--fs-xs, 12px)",
            lineHeight: 1.5,
            color: hero ? "#e6a99c" : tokens.color.terracotta,
            marginTop: 8,
          }}
        >
          {error}
        </div>
      ) : !rows ? (
        <Skeleton
          label="Loading net worth history"
          style={{ marginTop: hero ? "auto" : 0 }}
        >
          <DrawLine height={chartHeight} />
        </Skeleton>
      ) : (
        <>
          <div className="nw-chart" style={{ width: "100%", height: chartHeight, marginTop: hero ? "auto" : 0 }}>
            <ResponsiveContainer>
              <LineChart data={points} margin={{ top: 8, right: 6, left: 6, bottom: 0 }}>
                <XAxis
                  dataKey="month"
                  tick={{ fill: tickFill, fontSize: 12 }}
                  axisLine={false}
                  tickLine={false}
                  minTickGap={hero ? 24 : 5}
                />
                <YAxis
                  hide={hero}
                  domain={hero ? ["auto", "auto"] : undefined}
                  orientation="right"
                  tickFormatter={(v: number) => `${Math.round(v / 1_000_000)}M`}
                  tick={{ fill: tickFill, fontSize: 12 }}
                  axisLine={false}
                  tickLine={false}
                  width={40}
                />
                {!hideAmounts && (
                  <Tooltip
                    filterNull={false}
                    isAnimationActive={false}
                    content={<NetWorthTooltip mode={mode} newestMonth={newestMonth} />}
                  />
                )}
                {mode === "total" ? (
                  <>
                    <Line
                      type="monotone"
                      dataKey="totalMarket"
                      name="Net worth"
                      stroke={totalStroke}
                      strokeWidth={2.4}
                      dot={{ r: hero ? 2 : 2.5, fill: totalStroke, strokeWidth: 0 }}
                      activeDot={{ r: 3.5 }}
                      connectNulls={false}
                      isAnimationActive={!hidden}
                    />
                    {hasTotalAtCost && (
                      <Line
                        type="monotone"
                        dataKey="totalAtCost"
                        name="Net worth (at cost)"
                        stroke={totalStroke}
                        strokeWidth={2.4}
                        strokeDasharray="5 5"
                        dot={{ r: hero ? 2 : 2.5, fill: totalStroke, strokeWidth: 0 }}
                        activeDot={{ r: 3.5 }}
                        connectNulls={false}
                        isAnimationActive={!hidden}
                      />
                    )}
                  </>
                ) : (
                  <>
                    <Line
                      type="monotone"
                      dataKey="liquidTotal"
                      name="Liquid"
                      stroke={liquidStroke}
                      strokeWidth={2.4}
                      dot={{ r: hero ? 2 : 2.5, fill: liquidStroke, strokeWidth: 0 }}
                      activeDot={{ r: 3.5 }}
                      connectNulls={false}
                      isAnimationActive={!hidden}
                    />
                    <Line
                      type="monotone"
                      dataKey="investmentMarket"
                      name="Investment"
                      stroke={tokens.color.gold}
                      strokeWidth={2.4}
                      dot={{ r: hero ? 2 : 2.5, fill: tokens.color.gold, strokeWidth: 0 }}
                      activeDot={{ r: 3.5 }}
                      connectNulls={false}
                      isAnimationActive={!hidden}
                    />
                    {hasInvestmentAtCost && (
                      <Line
                        type="monotone"
                        dataKey="investmentAtCost"
                        name="Investment (at cost)"
                        stroke={tokens.color.gold}
                        strokeWidth={2.4}
                        strokeDasharray="5 5"
                        dot={{ r: hero ? 2 : 2.5, fill: tokens.color.gold, strokeWidth: 0 }}
                        activeDot={{ r: 3.5 }}
                        connectNulls={false}
                        isAnimationActive={!hidden}
                      />
                    )}
                  </>
                )}
                {showSeam && (
                  <ReferenceLine
                    x={seam}
                    stroke={hero ? "rgba(242,239,232,.18)" : tokens.color.border2}
                    strokeWidth={1}
                    label={{
                      value: "Market value →",
                      position: "insideTopRight",
                      fontSize: 12,
                      fill: tickFill,
                    }}
                  />
                )}
              </LineChart>
            </ResponsiveContainer>
          </div>
          {/* Why an account left the trend (it was unshared), as the server worded it. Text only, never a chart marker. */}
          {notes.length > 0 && (
            <ul style={{ listStyle: "none", margin: "8px 0 0", padding: 0 }}>
              {notes.map((n) => (
                <li
                  key={n}
                  style={{
                    fontSize: "var(--fs-xs, 12px)",
                    lineHeight: 1.5,
                    color: hero ? tokens.color.inkTextMuted : tokens.color.muted3,
                  }}
                >
                  {n}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
