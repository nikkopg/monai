"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { tokens, btn, btnGhost } from "../styles";
import ProposalDiff from "../components/ProposalDiff";
import TradeList from "../components/TradeList";
import TransferLine, { legCurrency } from "../components/TransferLine";
import type { DiffRow } from "../components/ProposalDiff";
import { hhmm, type ProposalRow, type TradePosition, type UploadMeta } from "../lib/inbox";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

// Shape of one entry in the SSE answer event's proposals[] (server contract).
// GET /threads/{id} never sends a token, so it is optional here.
export type ServerProposal = {
  id: string;
  token?: string | null;
  operation?: string | null;
  payload?: { operation: string; rows: DiffRow[]; attachment?: UploadMeta; positions?: TradePosition[] } | null;
  expires_at?: string | null;
  status?: string | null;
  channel?: string | null; // "upload": a card for the Inbox, never token-confirmable here (39 D-22)
};

export type Proposal = {
  id: string;
  token: string | null;
  operation: string | null;
  payload: { operation: string; rows: DiffRow[]; attachment?: UploadMeta; positions?: TradePosition[] } | null;
  expiresAt: Date | null;
  channel?: string | null;
  rejectedByStop?: boolean;
  // Live status joined by GET /threads/{id}; undefined for the in-view turn.
  liveStatus?: LiveStatus;
};

export type LiveStatus =
  | "pending"
  | "confirmed"
  | "rejected"
  | "expired"
  | "superseded"
  | "missing";

export function toProposal(p: ServerProposal): Proposal {
  const ms =
    typeof p.expires_at === "string" && p.expires_at !== ""
      ? Date.parse(p.expires_at)
      : NaN;
  return {
    id: p.id,
    token: p.token ?? null,
    operation: p.operation ?? null,
    payload: p.payload ?? null,
    expiresAt: Number.isNaN(ms) ? null : new Date(ms),
    channel: p.channel ?? null,
  };
}

// ---------------------------------------------------------------------------
// Proposal token custody (D-17). The token lives only in this tab's
// sessionStorage, keyed by proposal id. Every access is guarded: storage may be
// disabled. Tokens are never rendered, logged or put in a URL.
// ---------------------------------------------------------------------------

const TOKEN_PREFIX = "monai.proposalToken.";

export function saveProposalToken(id: string, token: string): void {
  try {
    sessionStorage.setItem(TOKEN_PREFIX + id, token);
  } catch {
    // ignore (e.g. storage disabled)
  }
}

export function readProposalToken(id: string): string | null {
  try {
    return sessionStorage.getItem(TOKEN_PREFIX + id);
  } catch {
    return null;
  }
}

export function clearProposalToken(id: string): void {
  try {
    sessionStorage.removeItem(TOKEN_PREFIX + id);
  } catch {
    // ignore (e.g. storage disabled)
  }
}

// ---------------------------------------------------------------------------
// ProposalCard — inline card with before→after diff + Approve/Reject + expiry
// (D-01, D-02, D-03, D-10). Rehydration decision table: 36-UI-SPEC section 7.
// ---------------------------------------------------------------------------

/** POST a confirm or reject; confirm is shared by the card and the plan bar. No React state. */
export async function decideProposal(
  id: string,
  action: "confirm" | "reject",
  token?: string | null
): Promise<{ ok: true } | { ok: false; text: string; decidedBy?: string; status?: string }> {
  try {
    const r = await fetch(`/api/proposals/${id}/${action}`, {
      method: "POST",
      // Only a confirm carries the single-use token.
      ...(action === "confirm"
        ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) }
        : {}),
    });
    if (r.ok) return { ok: true };
    const d = await r.json().catch(() => ({}));
    if (action === "confirm" && r.status === 410) return { ok: false, text: "Expired. Ask again to redo this" };
    const text = d.detail || `Error ${r.status}`;
    // A 409 that names the person who decided first (D-08).
    if (r.status === 409 && typeof d.decided_by === "string") return { ok: false, text, decidedBy: d.decided_by, status: d.status };
    return { ok: false, text };
  } catch (e: unknown) {
    return { ok: false, text: e instanceof Error ? e.message : "Network error" };
  }
}

export default function ProposalCard({
  proposal,
  onApplied,
  onRejected,
  inCancelledMessage,
  locked,
  externalError,
  step,
  onBusy,
}: {
  proposal: Proposal;
  onApplied: () => void;
  onRejected: () => void;
  inCancelledMessage?: boolean;
  /** Plan bar is running Approve all: disable both buttons. */
  locked?: boolean;
  /** Error from a plan-bar apply of this card. */
  externalError?: string | null;
  /** 1-based position in a multi-step plan. */
  step?: number;
  /** Own confirm/reject in flight, so the plan bar can hide Approve all. */
  onBusy?: (busy: boolean) => void;
}) {
  const [status, setStatus] = useState<"pending" | "applied" | "rejected">(
    "pending"
  );
  const [busy, setBusyState] = useState(false);
  const setBusy = (b: boolean) => {
    setBusyState(b);
    onBusy?.(b);
  };
  const [error, setError] = useState<string | null>(null);
  // A lost race (409 naming the winner) is a status, not an error.
  const [decided, setDecided] = useState<{ status: string; by: string } | null>(null);
  const [now, setNow] = useState(new Date());
  // undefined = storage not read yet (it is only read in an effect, never
  // during render); null = read and absent.
  const [stored, setStored] = useState<string | null | undefined>(undefined);

  // Tick every 10 s to update expiry display
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 10_000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (proposal.token === null) setStored(readProposalToken(proposal.id));
  }, [proposal.id, proposal.token]);

  const token = proposal.token ?? stored ?? null;
  const tokenChecked = proposal.token !== null || stored !== undefined;

  const expiresAt = proposal.expiresAt;
  const timeExpired = expiresAt !== null && now > expiresAt;
  const rows = proposal.payload?.rows ?? [];
  // Only a transfer whose legs differ in currency swaps the diff for the transfer line (D-04).
  const legs = rows[0]?.after as { leg_a?: Record<string, unknown>; leg_b?: Record<string, unknown> } | null | undefined;
  const xferLegs =
    proposal.operation === "add_transfer" && legs?.leg_a && legs.leg_b && legCurrency(legs.leg_a) !== legCurrency(legs.leg_b)
      ? legs
      : null;
  const unapprovableReason: string | null =
    rows.length === 0
      ? "Nothing to review: this proposal has no details, so it can't be approved. Reject it and ask again."
      : expiresAt === null
      ? "No expiry came with this proposal, so it can't be approved. Reject it and ask again."
      : null;

  // Decision table, first match wins (36-UI-SPEC section 7).
  const live = proposal.liveStatus;
  const stopCopy = !!proposal.rejectedByStop || !!inCancelledMessage;
  type View = "missing" | "applied" | "rejected" | "expired" | "pending";
  const view: View =
    live === "missing" || live === "superseded"
      ? "missing"
      : status === "applied" || live === "confirmed"
      ? "applied"
      : status === "rejected" || live === "rejected" || proposal.rejectedByStop
      ? "rejected"
      : live === "expired"
      ? "expired"
      : "pending";
  const expired = view === "expired" || (view === "pending" && timeExpired);
  const terminal = view !== "pending" || timeExpired;

  // The single-use token has no further purpose once the card is terminal.
  useEffect(() => {
    if (terminal) clearProposalToken(proposal.id);
  }, [terminal, proposal.id]);

  const pending = view === "pending";
  const shownExternal = pending && !busy ? externalError : null;
  const readOnly = pending && !expired && tokenChecked && token === null;
  const noticeId = `unapprovable-${proposal.id}`;
  const rejectDisabled = busy || !!locked || !pending || expired;
  const approveDisabled = rejectDisabled || unapprovableReason !== null || !token;
  const remMs = expiresAt ? expiresAt.getTime() - now.getTime() : 0;

  const cardStyle: React.CSSProperties = {
    background: tokens.color.card,
    border: `1px solid ${
      view === "applied"
        ? tokens.color.green
        : view === "rejected" || view === "missing"
        ? tokens.color.border2
        : "#cfe0d6"
    }`,
    borderLeft: `3px solid ${
      view === "rejected"
        ? tokens.color.terracotta
        : view === "missing"
        ? tokens.color.border2
        : tokens.color.green
    }`,
    borderRadius: 14,
    padding: "18px 20px",
    marginTop: 16,
    opacity: expired && pending ? 0.6 : 1,
  };

  async function decide(action: "confirm" | "reject") {
    setBusy(true);
    setError(null);
    try {
      const r = await decideProposal(proposal.id, action, token);
      if (r.ok) {
        setStatus(action === "confirm" ? "applied" : "rejected");
        clearProposalToken(proposal.id);
        if (action === "confirm") onApplied();
        else onRejected();
      } else if (r.decidedBy) {
        setDecided({ status: r.status ?? "", by: r.decidedBy });
      } else {
        setError(r.text);
      }
    } finally {
      setBusy(false);
    }
  }

  const small: React.CSSProperties = {
    color: tokens.color.muted3,
    fontSize: "var(--fs-body, 14px)",
    lineHeight: 1.5,
  };

  if (view === "missing") {
    return (
      <div style={cardStyle}>
        <div style={small}>This proposal is no longer available.</div>
      </div>
    );
  }

  const expiryLine =
    !expired && expiresAt ? (
      <span
        style={{ marginLeft: "auto", fontSize: "var(--fs-xs, 12px)", color: tokens.color.muted3 }}
      >
        expires {hhmm(expiresAt.getTime())} · in{" "}
        {remMs < 60000 ? "under 1" : Math.floor(remMs / 60000)} min
      </span>
    ) : null;

  return (
    <div style={cardStyle}>
      <div
        style={{
          fontSize: "var(--fs-xs, 11px)",
          letterSpacing: ".1em",
          textTransform: "uppercase",
          color: tokens.color.green,
          fontWeight: 700,
          marginBottom: 10,
        }}
      >
        {step ? `${step}. ` : ""}Proposed {(proposal.operation ?? "write").replace(/_/g, " ")}
      </div>

      {xferLegs ? (
        <TransferLine legA={xferLegs.leg_a} legB={xferLegs.leg_b} showRate />
      ) : proposal.operation === "add_trades" ? (
        <TradeList
          rows={rows as ProposalRow[]}
          positions={proposal.payload?.positions}
          extra={(i) =>
            (rows[i] as ProposalRow).possible_duplicate && (
              <div style={{ marginTop: 4, color: tokens.color.terracottaText, fontSize: "var(--fs-xs, 12px)" }}>
                Possible duplicate. Skip it in the Inbox if it&apos;s already recorded.
              </div>
            )
          }
        />
      ) : (
        rows.length > 0 && <ProposalDiff rows={rows} dimColor={tokens.color.muted3} />
      )}

      {pending && !readOnly && unapprovableReason && (
        <div id={noticeId} style={{ ...small, marginTop: 8 }}>
          {unapprovableReason}
        </div>
      )}
      {expired && (
        <div style={{ ...small, marginTop: 10 }}>
          Expired. Ask again to redo this
        </div>
      )}
      {view === "applied" && (
        <div style={{ color: tokens.color.green, fontSize: "var(--fs-body, 14px)", marginTop: 10 }}>
          Applied successfully.
        </div>
      )}
      {view === "rejected" && (
        <div style={{ ...small, marginTop: 10 }}>
          {stopCopy
            ? "Rejected. The run was stopped. No changes made."
            : "Rejected. No changes made."}
        </div>
      )}
      {/* A plan-bar error is stale once the card leaves pending or retries itself. */}
      {(error ?? shownExternal) && (
        <div
          style={{ color: tokens.color.terracottaText, fontSize: "var(--fs-xs, 12px)", marginTop: 8 }}
        >
          {error ?? shownExternal}
        </div>
      )}

      {readOnly && (
        <>
          <div style={{ ...small, marginTop: 10 }}>
            This chat can no longer approve this change. Review and approve it in
            the Inbox.
          </div>
          <div
            style={{
              display: "flex",
              gap: 10,
              marginTop: 16,
              alignItems: "center",
            }}
          >
            <Link
              href="/inbox"
              data-testid="proposal-open-inbox"
              style={{
                ...btnGhost,
                color: tokens.color.ink,
                textDecoration: "none",
                minHeight: 36,
                padding: "8px 16px",
                display: "inline-flex",
                alignItems: "center",
              }}
            >
              Open in Inbox
            </Link>
            {expiryLine}
          </div>
        </>
      )}

      {decided && (
        <div role="status" style={{ color: tokens.color.muted3, fontSize: "var(--fs-body, 14px)", marginTop: 8, overflowWrap: "anywhere" }}>
          Already {decided.status === "rejected" ? "rejected" : "approved"} by {decided.by}
        </div>
      )}

      {pending && !readOnly && tokenChecked && !expired && !decided && (
        <div
          style={{ display: "flex", gap: 10, marginTop: 16, alignItems: "center" }}
        >
          <button
            style={{
              ...btn,
              opacity: approveDisabled ? 0.5 : 1,
              cursor: approveDisabled ? "not-allowed" : "pointer",
            }}
            onClick={() => void decide("confirm")}
            disabled={approveDisabled}
            aria-describedby={unapprovableReason ? noticeId : undefined}
          >
            {busy ? "…" : "Approve"}
          </button>
          <button
            style={{
              ...btnGhost,
              cursor: rejectDisabled ? "not-allowed" : "pointer",
            }}
            onClick={() => void decide("reject")}
            disabled={rejectDisabled}
          >
            {busy ? "…" : "Reject"}
          </button>
          {expiryLine}
        </div>
      )}
    </div>
  );
}
