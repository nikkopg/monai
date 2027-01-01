// A batch of buys and sells as readable lines, shared by the Inbox card (with
// skip buttons and duplicate flags) and the chat proposal card (read-only).
// Every row is shown, never a preview: approving applies all of them.
import type { ReactNode } from "react";
import { fmtMoney, fmtRowDate, type ProposalRow, type TradePosition } from "../lib/inbox";
import { tokens } from "../styles";

const c = tokens.color;
const text = (v: unknown): string => (v === null || v === undefined ? "" : String(v));
const small: React.CSSProperties = { fontSize: "var(--fs-xs, 12px)", color: c.muted3 };

export default function TradeList({
  rows,
  positions,
  action,
  extra,
}: {
  rows: ProposalRow[];
  positions?: TradePosition[];
  action?: (i: number) => ReactNode;
  extra?: (i: number) => ReactNode;
}) {
  const held = (positions ?? []).filter((p) => p.before !== "0");
  return (
    <div style={{ fontSize: "var(--fs-body, 14px)", color: c.ink }}>
      {held.length > 0 && (
        <div data-testid="trade-positions" style={{ marginBottom: 12 }}>
          <strong>You already hold some of these.</strong> If your holding already includes these trades, approving
          counts them twice.
          <ul style={{ ...small, margin: "4px 0 0", paddingLeft: 18 }}>
            {held.map((p) => (
              <li key={`${p.platform}/${p.ticker}`}>
                {p.ticker} on {p.platform}: {p.before} now, {p.after} if every trade is recorded
              </li>
            ))}
          </ul>
        </div>
      )}
      <ol style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {rows.map((row, i) => {
          const a = row.after ?? {};
          const sell = a.side === "sell";
          const skipped = row.skip === true;
          const fee = text(a.fee);
          return (
            <li
              key={i}
              data-testid="trade-row"
              style={{ padding: "10px 0", borderTop: i > 0 ? `1px solid ${c.borderInner}` : undefined }}
            >
              <div style={{ display: "flex", gap: 12, justifyContent: "space-between", alignItems: "flex-start" }}>
                <div style={{ overflowWrap: "anywhere", minWidth: 0, color: skipped ? c.muted3 : c.ink }}>
                  <div style={skipped ? { textDecoration: "line-through" } : undefined}>
                    {i + 1}. {fmtRowDate(a.date)} · {sell ? "Sell" : "Buy"} {text(a.quantity)} {text(a.ticker)} at{" "}
                    {text(a.price)} {text(a.event_currency)}
                  </div>
                  <div style={small}>
                    {skipped && "Skipped · "}
                    {fmtMoney(a.cash_amount, a.cash_currency)} {text(a.cash_currency)} {sell ? "into" : "from"}{" "}
                    {text(a.source_account_name)} · {text(a.platform)}
                    {fee !== "" && ` · fee ${fee} ${text(a.fee_kind === "coin" ? a.ticker : a.event_currency)}`}
                    {text(a.notes) !== "" && ` · ${text(a.notes)}`}
                  </div>
                </div>
                {action?.(i)}
              </div>
              {extra?.(i)}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
