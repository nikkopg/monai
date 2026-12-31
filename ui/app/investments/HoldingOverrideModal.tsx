"use client";

import { useEffect, useId, useRef, useState } from "react";
import useDialog from "../components/useDialog";

import { card, input, btn, label, tokens } from "../styles";
import { hint } from "../settings/mcpShared";
import { extractDetail } from "../lib/api";
import { fmtAmount } from "../lib/money";
import type { PlatformOption, HoldingRow } from "./page";
import { assetLabel } from "../overview/holdings";
import BondFields from "./BondFields";
import { termsBody, termsFromInfo, termsValid, type BondTermsInput } from "../lib/bond";

// ---------------------------------------------------------------------------
// HoldingOverrideModal — D-03 direct override escape hatch. Sets a holding's
// position directly, bypassing the event ledger. Used on Investments (with a
// muted italic warning) and by setup step 2 (`heading` and `intro`, 52-04).
// Dual-mode via `editingHolding == null`: create -> POST /api/holdings, edit ->
// PUT /api/holdings/{id}. A new holding is IDR or USD, starting as its
// platform's currency; the backend keeps a dollar cost in rupiah, so an edit
// shows the currency read-only and the cost as IDR.
//
// Quick 261117-rw1: asset type Bond (SBN) relabels Quantity to Nominal (IDR),
// fills an empty avg cost with 1 and adds BondFields; the terms go out as `bond`
// (this is also where a floating rate is edited when it resets).
// ---------------------------------------------------------------------------

type Props = {
  editingHolding: HoldingRow | null;
  platforms: PlatformOption[];
  // Setup's plain words: `heading` replaces the title and the submit label, `intro` the warning.
  heading?: string;
  intro?: string;
  onClose: () => void;
  onSaved: () => void;
};

const ASSET_TYPES = ["crypto", "idx_stock", "mutual_fund", "bond", "other"] as const;

const help: React.CSSProperties = { ...hint, margin: "4px 0 0" };

export default function HoldingOverrideModal({
  editingHolding,
  platforms,
  heading,
  intro,
  onClose,
  onSaved,
}: Props) {
  const isEdit = editingHolding != null;
  const title = heading ?? (isEdit ? "Save holding" : "Add holding directly");

  const [ticker, setTicker] = useState(editingHolding?.ticker ?? "");
  const [assetType, setAssetType] = useState<string>(
    editingHolding?.asset_type ?? "crypto"
  );
  // Platform is required (no more "(unassigned)"): editing keeps the
  // holding's existing platform; creating defaults to the first platform.
  const [platformId, setPlatformId] = useState<string>(
    editingHolding?.platform_id != null
      ? String(editingHolding.platform_id)
      : platforms.length > 0
      ? String(platforms[0].id)
      : ""
  );
  const [quantity, setQuantity] = useState(
    editingHolding ? String(editingHolding.quantity) : ""
  );
  const [avgCost, setAvgCost] = useState(
    editingHolding ? String(editingHolding.avg_cost) : ""
  );
  const [filled, setFilled] = useState(false); // the cost on screen is the dialog's 1, not the person's
  const [purchaseDate, setPurchaseDate] = useState("");
  const [coingeckoId, setCoingeckoId] = useState(
    editingHolding?.coingecko_id ?? ""
  );

  const bondMode = assetType === "bond";
  const [picked, setPicked] = useState<string | null>(null); // null: follow the platform
  const platformCcy = platforms.find((p) => String(p.id) === platformId)?.currency ?? "IDR";
  const currency = isEdit ? editingHolding.currency ?? "IDR" : bondMode ? "IDR" : picked ?? platformCcy;
  // The stored average is rupiah whatever the position's currency, so an edit shows it as such.
  const costCcy = isEdit ? "IDR" : currency;
  const total =
    quantity !== "" && avgCost !== ""
      ? `Total cost: ${costCcy === "USD" ? "" : "Rp "}${fmtAmount(Number(quantity) * Number(avgCost), costCcy)}`
      : null;
  const unpriced = assetType === "mutual_fund" || assetType === "other";
  const id = useId();
  const [terms, setTerms] = useState<BondTermsInput>(termsFromInfo(editingHolding?.bond));
  // IDR liquid accounts, fetched once and only when a bond is being set up. null: not loaded.
  const [coupAccounts, setCoupAccounts] = useState<{ id: number; name: string }[] | null>(null);
  useEffect(() => {
    if (!bondMode || coupAccounts) return;
    let cancelled = false;
    (async () => {
      try {
        const r = await fetch("/api/accounts");
        if (!r.ok) return;
        const all: { id: number; name: string; type: string | null; currency: string | null }[] =
          await r.json();
        if (!cancelled)
          setCoupAccounts(all.filter((a) => a.type === "liquid" && (a.currency ?? "IDR") === "IDR"));
      } catch {
        // stays not loaded: the select is empty and Save stays disabled
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [bondMode, coupAccounts]);

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const body: Record<string, unknown> = {
        ticker: ticker.trim(),
        quantity: parseFloat(quantity),
        avg_cost: parseFloat(avgCost),
        asset_type: assetType,
        platform_id: parseInt(platformId, 10),
        currency,
        coingecko_id: coingeckoId.trim() || null,
      };
      if (purchaseDate) body.purchase_date = purchaseDate;
      if (bondMode) body.bond = termsBody(terms);

      const url = isEdit
        ? `/api/holdings/${editingHolding!.id}`
        : "/api/holdings";
      const method = isEdit ? "PUT" : "POST";

      const r = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }).catch(() => null);
      if (r?.ok) {
        onSaved();
        onClose();
      } else {
        // 502 and up is the proxy, not a refusal: the save may have gone through.
        setError(
          !r || r.status >= 502
            ? "Couldn't save holding: monai can't be reached. Check your connection, then try again."
            : `Couldn't save holding: ${await extractDetail(r)}. Nothing was changed.`
        );
      }
    } finally {
      setSaving(false);
    }
  }

  // Dialog keyboard behaviour (F002): focus inside, Escape closes, Tab wraps.
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useDialog(dialogRef, saving ? null : onClose);

  return (
    <div
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(15,17,21,0.72)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 100,
      }}
      onClick={onClose}
    >
      <div
        style={{
          ...card,
          maxWidth: 546, // border-box; the width this card has always drawn
          width: "100%",
          padding: 32,
          margin: 0,
          // Help lines and bond fields make the card taller than a phone: scroll inside it
          // so Save stays reachable.
          maxHeight: "calc(100dvh - 32px)",
          overflowY: "auto",
          boxSizing: "border-box",
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 id={titleId} style={{ fontSize: 20, fontWeight: 600, margin: "0 0 8px" }}>
          {title}
        </h2>
        {intro ? (
          <p style={{ ...label, marginBottom: 16 }}>{intro}</p>
        ) : (
          <p
            style={{
              ...label,
              fontStyle: "italic",
              marginBottom: 16,
            }}
          >
            This directly sets the holding&apos;s position, bypassing the event
            ledger. Prefer &quot;Log event&quot; for a normal buy/sell.
          </p>
        )}
        <form onSubmit={handleSubmit}>
          <div
            className="form-grid"
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: 10,
              marginBottom: 10,
            }}
          >
            <div>
              <label style={label} htmlFor={`${id}ticker`}>Ticker</label>
              <input
                id={`${id}ticker`}
                style={input}
                required
                value={ticker}
                placeholder="BBCA"
                onChange={(e) => setTicker(e.target.value)}
              />
            </div>
            <div>
              <label style={label} htmlFor={`${id}type`}>Asset type</label>
              <select
                id={`${id}type`}
                style={input}
                value={assetType}
                aria-describedby={unpriced ? `${id}type-help` : undefined}
                onChange={(e) => {
                  const next = e.target.value;
                  setAssetType(next);
                  if (isEdit) return;
                  if (next === "bond" && avgCost === "") {
                    setAvgCost("1");
                    setFilled(true);
                  } else if (next !== "bond" && filled) {
                    // A cost nobody typed is never saved for anything but a bond.
                    setAvgCost("");
                    setFilled(false);
                  }
                }}
              >
                {ASSET_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {assetLabel(t)}
                  </option>
                ))}
              </select>
              {unpriced && (
                <p id={`${id}type-help`} style={help}>
                  monai can&apos;t look up this price. Set it from the holding&apos;s menu on Investments. Until then it
                  isn&apos;t counted in your net worth.
                </p>
              )}
            </div>
            <div>
              <label style={label} htmlFor={`${id}platform`}>Platform</label>
              <select
                id={`${id}platform`}
                style={input}
                required
                value={platformId}
                onChange={(e) => setPlatformId(e.target.value)}
              >
                {platforms.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
              {platforms.length === 0 && (
                <p style={{ ...label, fontSize: "var(--fs-xs, 11px)", marginTop: 4, color: "#b5503f" }}>
                  Add a platform first
                </p>
              )}
            </div>
            <div>
              <label style={label} htmlFor={`${id}qty`}>{bondMode ? "Nominal (IDR)" : "Quantity"}</label>
              <input
                id={`${id}qty`}
                style={input}
                type="number"
                step="any"
                required
                value={quantity}
                aria-describedby={assetType === "idx_stock" ? `${id}qty-help` : undefined}
                onChange={(e) => setQuantity(e.target.value)}
              />
              {assetType === "idx_stock" && (
                <p id={`${id}qty-help`} style={help}>
                  Count shares, not lots (1 lot is 100 shares). Stocks here means Indonesian stocks; for any other,
                  choose Other.
                </p>
              )}
            </div>
            <div>
              <label style={label} htmlFor={`${id}cost`}>Avg cost ({costCcy})</label>
              <input
                id={`${id}cost`}
                style={input}
                type="number"
                min={bondMode ? "0" : undefined}
                step={bondMode ? "0.01" : "any"}
                required
                value={avgCost}
                aria-describedby={total ? `${id}cost-help ${id}total` : `${id}cost-help`}
                onChange={(e) => {
                  setAvgCost(e.target.value);
                  setFilled(false);
                }}
              />
              <p id={`${id}cost-help`} style={help}>
                {bondMode
                  ? "The price for each rupiah of nominal. Leave it at 1 if you paid face value; a bond bought at 101% costs 1.01. Use at most two decimals."
                  : "What you paid for one unit, on average. Your app usually calls it average price or average cost."}
              </p>
              {total && <p id={`${id}total`} style={{ ...help, color: tokens.color.text }}>{total}</p>}
            </div>
            <div>
              <label style={label} htmlFor={`${id}date`}>Purchase date</label>
              <input
                id={`${id}date`}
                style={input}
                type="date"
                value={purchaseDate}
                onChange={(e) => setPurchaseDate(e.target.value)}
              />
            </div>
            <div>
              <label style={label} htmlFor={`${id}ccy`}>Currency</label>
              {isEdit ? (
                <input id={`${id}ccy`} style={input} value={currency} readOnly disabled />
              ) : (
                <select
                  id={`${id}ccy`}
                  style={{ ...input, minHeight: 44 }}
                  value={currency}
                  disabled={bondMode}
                  onChange={(e) => setPicked(e.target.value)}
                >
                  <option>IDR</option>
                  <option>USD</option>
                </select>
              )}
            </div>
            {bondMode && coupAccounts?.length === 0 && (
              <p style={{ ...help, gridColumn: "1 / -1", color: tokens.color.text }}>
                A bond needs a rupiah account for its coupons, and you don&apos;t have one yet. Add one first, then
                add the bond.
              </p>
            )}
            {bondMode && (
              <BondFields
                value={terms}
                onChange={setTerms}
                nominal={parseFloat(quantity) || 0}
                accounts={coupAccounts ?? []}
              />
            )}
            {assetType === "crypto" && (
              <div style={{ gridColumn: "1 / -1" }}>
                <label style={label} htmlFor={`${id}coin`}>CoinGecko id (optional)</label>
                <input
                  id={`${id}coin`}
                  style={input}
                  value={coingeckoId}
                  placeholder="bittensor"
                  aria-describedby={`${id}coin-help`}
                  onChange={(e) => setCoingeckoId(e.target.value)}
                />
                <p id={`${id}coin-help`} style={help}>
                  monai knows BTC, ETH, SOL, USDT, USDC, BNB, XRP, ADA, DOGE and MATIC. Any other coin needs its id, or it
                  isn&apos;t counted in your net worth. The id is shown as API ID on the coin&apos;s page at{" "}
                  <a href="https://www.coingecko.com" target="_blank" rel="noopener noreferrer">
                    coingecko.com
                  </a>
                  , for example bittensor.
                </p>
              </div>
            )}
          </div>

          {error && (
            <p role="alert" style={{ ...hint, color: tokens.color.terracottaText, margin: "16px 0 0", overflowWrap: "anywhere" }}>
              {error}
            </p>
          )}
          <div
            style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 16 }}
          >
            <button
              type="button"
              disabled={saving}
              onClick={onClose}
              style={{
                background: "transparent",
                color: "#716c5f",
                border: "none",
                padding: "8px 16px",
                fontSize: "var(--fs-body, 14px)",
                cursor: "pointer",
              }}
            >
              Cancel
            </button>
            <button
              style={btn}
              type="submit"
              disabled={saving || platforms.length === 0 || (bondMode && !termsValid(terms))}
            >
              {saving ? "Saving…" : title}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
