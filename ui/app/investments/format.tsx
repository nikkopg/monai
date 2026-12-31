// Formatting shared by the Investments page, the platform page and Closed positions.
// Signed IDR figures use fmtAmountSigned (lib/money), whole ones fmtPlain (lib/api).
import { tokens } from "../styles";

// Green for gains, terracotta for losses (paired with the +/- sign, WCAG 1.4.1).
export const pnlColor = (n: number) => (n >= 0 ? tokens.color.green : tokens.color.terracotta);

// Up to 8 decimals for crypto, 2 for everything else.
export const fmtQty = (n: number, assetType: string | null) =>
  n.toLocaleString("en-US", { maximumFractionDigits: assetType === "crypto" ? 8 : 2 });

// USD figure on top, the IDR figure in small muted text underneath.
export const withIdr = (primary: string, idrText: string, title?: string) => (
  <>
    <span style={{ display: "block" }}>{primary}</span>
    <span style={{ display: "block", fontSize: "var(--fs-xs, 12px)", color: tokens.color.muted3 }} title={title}>
      {idrText}
    </span>
  </>
);

// One fill per ticker, always the same one. The second is sage lightened so ink text
// passes: every fill + text pair is >= 4.5:1.
const BADGE_COLORS = ["#d8b26a", "#6fa287", "#2f6f4f", "#8fae9c", "#b5503f"];
// Fills where ink text out-contrasts white.
const BADGE_INK = new Set(["#d8b26a", "#6fa287", "#8fae9c"]);

// Decorative: the full ticker is always written beside it.
export function TickerBadge({ ticker, small = false, className }: { ticker: string; small?: boolean; className?: string }) {
  let h = 0;
  for (let i = 0; i < ticker.length; i++) h = (h * 31 + ticker.charCodeAt(i)) >>> 0;
  const fill = BADGE_COLORS[h % BADGE_COLORS.length];
  const size = small ? 24 : 32;
  return (
    <span
      aria-hidden="true"
      className={className}
      style={{
        width: size,
        height: size,
        borderRadius: small ? 7 : 9,
        background: fill,
        color: BADGE_INK.has(fill) ? tokens.color.ink : "#fff",
        display: "inline-flex",
        alignItems: "center",
        justifyContent: "center",
        fontSize: small ? 9 : "var(--fs-xs, 12px)",
        fontWeight: 700,
        flexShrink: 0,
      }}
    >
      {ticker.slice(0, 4)}
    </span>
  );
}
