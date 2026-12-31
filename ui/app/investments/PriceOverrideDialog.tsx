"use client";

import { useState } from "react";
import Modal from "../components/Modal";

import { input, btn, btnText, label } from "../styles";
import { send } from "../lib/api";
import type { HoldingRow } from "./page";

// ---------------------------------------------------------------------------
// PriceOverrideDialog (INV-04, D-11) — manually set a holding's price. Writes
// price_cache source='manual' via POST /api/prices/override; the newest row
// wins as "current price", so P&L updates immediately on refetch.
// ---------------------------------------------------------------------------

type Props = {
  holding: HoldingRow;
  onClose: () => void;
  onSaved: () => void;
};

const muted = "#716c5f";

export default function PriceOverrideDialog({ holding, onClose, onSaved }: Props) {
  const [price, setPrice] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    const failed = await send("/api/prices/override", "POST", { ticker: holding.ticker, price: parseFloat(price) });
    setSaving(false);
    if (failed !== null) {
      setError(`Couldn't set price: ${failed}. Nothing was changed.`);
      return;
    }
    onSaved();
    onClose();
  }

  return (
    <Modal title={`Set price · ${holding.ticker}`} onClose={onClose} saving={saving} maxWidth={410} padding={24}>
      <p style={{ fontSize: "var(--fs-xs, 12px)", color: muted, margin: "0 0 16px" }}>
        Current:{" "}
        {holding.current_price != null
          ? new Intl.NumberFormat("en-US").format(holding.current_price)
          : "–"}
        {holding.price_source ? ` · ${holding.price_source}` : ""}
      </p>
      <form onSubmit={handleSubmit}>
        <label style={label}>New price (IDR)</label>
        <input
          style={input}
          type="number"
          step="any"
          required
          autoFocus
          value={price}
          onChange={(e) => setPrice(e.target.value)}
        />
        <p style={{ fontSize: "var(--fs-xs, 11px)", color: muted, margin: "8px 0 0" }}>
          A manual price is used until the next successful live fetch replaces
          it.
        </p>
        <div
          style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 16 }}
        >
          <button type="button" disabled={saving} onClick={onClose} style={btnText}>
              Cancel
            </button>
          <button style={btn} type="submit" disabled={saving}>
            {saving ? "Saving…" : "Set price"}
          </button>
          {error && (
            <span style={{ color: "#b5503f", fontSize: "var(--fs-xs, 12px)" }}>{error}</span>
          )}
        </div>
      </form>
    </Modal>
  );
}
