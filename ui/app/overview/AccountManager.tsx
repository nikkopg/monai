"use client";

import { useState } from "react";

import { card, input, btn, label, tokens } from "../styles";
import { sectionTitle } from "../investments/sectionStyles";
import { extractDetail } from "../lib/api";
import RowMenu, { type RowMenuItem } from "../components/RowMenu";
import ConfirmDialog from "./ConfirmDialog";
import AdjustBalanceModal from "./AdjustBalanceModal";
import { leaveBody, sharedWithLine } from "../lib/share";
import ShareDialog from "./ShareDialog";

// ---------------------------------------------------------------------------
// AccountManager — list accounts with inline edit + delete (D-05/D-06), plus
// a per-row "Adjust balance" action (ACCT-02, D-01/D-02/D-07).
// Delete flow:
//   1. ConfirmDialog "Delete this account? This can't be undone."
//   2. DELETE /api/accounts/{id}
//   3. If 422 -> read detail.affected_count, swap the dialog content (via the
//      children slot) for a destination-account <select> + reassign copy.
//   4. On confirming the destination, re-issue DELETE with ?reassign_to=.
// ---------------------------------------------------------------------------

// current_balance is required — the parent (cashflow/page.tsx) always passes
// the richer per-account balance rows from GET /cashflow/summary (period_net is
// simply ignored here). It is the IDR value, null for a USD account with no
// rate; the AdjustBalanceModal works against native_balance instead (D-08).
// `type` (WR-04) distinguishes liquid vs investment accounts. GET
// /cashflow/summary returns account_balances() unfiltered, so investment-type
// rows arrive here too — an Adjustment written against them never reaches
// net_worth() (its liquid side filters type == 'liquid'), so the "Adjust
// balance" trigger is gated to liquid accounts only.
export type Account = {
  id: number;
  name: string;
  current_balance: number | null;
  type: string;
  currency?: string | null; // absent means IDR
  native_balance?: number;
  fx_rate?: number | null;
  fx_as_of?: string | null;
  fx_stale?: boolean;
  // Sharing (Phase 49, from GET /accounts, merged by id in Settings). Absent
  // means "mine, not shared", so the Overview and test callers keep working.
  is_owner?: boolean;
  owner_username?: string;
  member_usernames?: string[];
  inactive_member_usernames?: string[];
};

// Another person on this monai, from GET /users/directory (id + username only).
export type Person = { id: number; username: string };

const ccy = (a: Account) => a.currency ?? "IDR";

type Props = {
  accounts: Account[];
  onChanged: () => void;
  people?: Person[]; // who an owner could share with; empty hides "Share account"
  me?: string; // signed-in username
};

type DeleteFlowState =
  | { stage: "idle" }
  | { stage: "confirm"; account: Account }
  | { stage: "reassign"; account: Account; affectedCount: number; targetId: string };

export default function AccountManager({ accounts, onChanged, people = [], me = "" }: Props) {
  // D-06: records can only move into an account of the same currency, and only
  // one the person owns (a member cannot move records into another's account).
  const reassignCandidates = (account: Account) =>
    accounts.filter((a) => a.id !== account.id && ccy(a) === ccy(account) && a.is_owner !== false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState("");
  const [newCurrency, setNewCurrency] = useState("IDR");
  const [error, setError] = useState<string | null>(null);
  const [deleteFlow, setDeleteFlow] = useState<DeleteFlowState>({ stage: "idle" });
  const [adjustingAccount, setAdjustingAccount] = useState<Account | null>(null);
  const [sharingAccount, setSharingAccount] = useState<Account | null>(null);
  const [leaving, setLeaving] = useState<Account | null>(null);
  const [leaveError, setLeaveError] = useState<string | null>(null);

  // An account action answered 404: say so, close what was open, refetch (D-05).
  function stale() {
    setError("That account isn't available any more. The list has been refreshed.");
    setSharingAccount(null);
    setLeaving(null);
    setDeleteFlow({ stage: "idle" });
    onChanged();
  }

  const line = (a: Account) =>
    sharedWithLine({
      isOwner: a.is_owner !== false,
      owner: a.owner_username ?? "",
      members: (a.member_usernames ?? []).map((n) => ((a.inactive_member_usernames ?? []).includes(n) ? `${n} (inactive)` : n)),
      me,
    });

  // Menu by role (D-09, D-15). The backend refuses every owner-only action, so
  // hiding an item is convenience, not the control.
  function menuItems(a: Account): RowMenuItem[] {
    // WR-04: only liquid accounts propagate to net_worth(). WR-11: menuitems
    // are real <button>s, keyboard-operable; this is the entry point to a
    // balance-rewriting flow.
    const adjust: RowMenuItem[] =
      a.type === "liquid" ? [{ label: "Adjust balance", onSelect: () => setAdjustingAccount(a) }] : [];
    if (a.is_owner === false) {
      return [
        ...adjust,
        {
          label: "Leave account",
          destructive: true,
          onSelect: () => {
            setLeaveError(null);
            setLeaving(a);
          },
        },
      ];
    }
    const hasMembers = (a.member_usernames ?? []).length > 0;
    // Someone to share with, or someone already shared with; investment accounts never (D-09, D-10).
    const share: RowMenuItem[] =
      a.type !== "liquid"
        ? []
        : hasMembers
          ? [{ label: "Manage sharing", onSelect: () => setSharingAccount(a) }]
          : people.length > 0
            ? [{ label: "Share account", onSelect: () => setSharingAccount(a) }]
            : [];
    return [
      {
        label: "Edit",
        onSelect: () => {
          setEditingId(a.id);
          setEditName(a.name);
        },
      },
      ...share,
      ...adjust,
      {
        label: "Delete",
        destructive: true,
        disabled: hasMembers,
        title: hasMembers ? "Stop sharing it first" : undefined,
        onSelect: () => setDeleteFlow({ stage: "confirm", account: a }),
      },
    ];
  }

  async function saveAdd(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await fetch("/api/accounts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: newName, type: "liquid", currency: newCurrency }),
      });
      if (r.ok) {
        setNewName("");
        setNewCurrency("IDR");
        setAdding(false);
        onChanged();
      } else {
        const detail = await extractDetail(r);
        setError(`Couldn't save account: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setError(
        `Couldn't save account: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  async function saveEdit(id: number) {
    setError(null);
    try {
      const r = await fetch(`/api/accounts/${id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: editName }),
      });
      if (r.ok) {
        setEditingId(null);
        onChanged();
      } else {
        const detail = await extractDetail(r);
        setError(`Couldn't save account: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setError(
        `Couldn't save account: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  const deleteFail = (detail: string) => `Couldn't delete: ${detail}. Nothing was changed.`;

  async function confirmDelete(account: Account) {
    setError(null);
    try {
      const r = await fetch(`/api/accounts/${account.id}`, { method: "DELETE" });
      if (r.ok) {
        setDeleteFlow({ stage: "idle" });
        onChanged();
        return;
      }
      if (r.status === 404) return stale();
      // Only the "records use this account" 422 carries a count and opens the
      // reassign dialog; any other 422 (Stop sharing it first included) is a
      // plain refusal and reads inline.
      const errBody = r.status === 422 ? await r.clone().json().catch(() => null) : null;
      const d = errBody?.detail;
      if (d && typeof d === "object" && !Array.isArray(d) && "affected_count" in d) {
        const candidates = reassignCandidates(account);
        setDeleteFlow({
          stage: "reassign",
          account,
          affectedCount: d.affected_count ?? 0,
          targetId: candidates[0] ? String(candidates[0].id) : "",
        });
        return;
      }
      setError(deleteFail(await extractDetail(r)));
      setDeleteFlow({ stage: "idle" });
    } catch (e) {
      setError(deleteFail(e instanceof Error ? e.message : "Network error"));
      setDeleteFlow({ stage: "idle" });
    }
  }

  async function confirmReassignDelete() {
    if (deleteFlow.stage !== "reassign") return;
    const { account, targetId } = deleteFlow;
    if (targetId === "") return;
    setError(null);
    try {
      const r = await fetch(
        `/api/accounts/${account.id}?reassign_to=${targetId}`,
        { method: "DELETE" }
      );
      if (r.ok) {
        setDeleteFlow({ stage: "idle" });
        onChanged();
      } else if (r.status === 404) {
        stale();
      } else {
        setError(deleteFail(await extractDetail(r)));
        setDeleteFlow({ stage: "idle" });
      }
    } catch (e) {
      setError(deleteFail(e instanceof Error ? e.message : "Network error"));
      setDeleteFlow({ stage: "idle" });
    }
  }

  // Leave (SHARE-04). The signed-in id isn't on /auth/me, so the member's own
  // row is found in the account's member list by username.
  async function confirmLeave(a: Account) {
    setLeaveError(null);
    const fail = (detail: string) => setLeaveError(`Couldn't leave: ${detail}. Nothing was changed.`);
    try {
      const list = await fetch(`/api/accounts/${a.id}/members`);
      if (list.status === 404) return stale();
      if (!list.ok) return fail(await extractDetail(list));
      const mine = ((await list.json()).members as Person[] | undefined)?.find((m) => m.username === me);
      if (!mine) return fail("you no longer have access to this account");
      const r = await fetch(`/api/accounts/${a.id}/members/${mine.id}`, { method: "DELETE" });
      if (r.ok) {
        setLeaving(null);
        onChanged();
      } else if (r.status === 404) {
        stale();
      } else {
        fail(await extractDetail(r));
      }
    } catch (e) {
      fail(e instanceof Error ? e.message : "Network error");
    }
  }

  return (
    <section id="accounts" style={card}>
      <h2 style={{ ...sectionTitle, marginBottom: 12 }}>Accounts</h2>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "var(--fs-body, 13px)" }}>
        <tbody>
          {accounts.map((a) => (
            <tr key={a.id} style={{ borderTop: "1px solid #e7e1d5" }}>
              <td style={{ padding: "8px 4px" }}>
                {editingId === a.id ? (
                  <input
                    style={input}
                    value={editName}
                    onChange={(e) => setEditName(e.target.value)}
                  />
                ) : (
                  a.name
                )}
                <span
                  style={{
                    marginLeft: 8,
                    padding: "4px 8px",
                    background: tokens.color.tintNeutral,
                    color: tokens.color.muted3,
                    fontSize: "var(--fs-xs, 12px)",
                    fontWeight: 600,
                    borderRadius: tokens.radius.pill,
                    whiteSpace: "nowrap",
                    flexShrink: 0,
                  }}
                >
                  {a.currency ?? "IDR"}
                </span>
                {line(a) && (
                  <div
                    title={(a.member_usernames ?? []).join(", ")}
                    style={{
                      marginTop: 4,
                      fontSize: "var(--fs-xs, 12px)",
                      color: tokens.color.muted3,
                      overflowWrap: "anywhere",
                    }}
                  >
                    {line(a)}
                  </div>
                )}
              </td>
              <td style={{ padding: "8px 4px", textAlign: "right", whiteSpace: "nowrap" }}>
                {editingId === a.id ? (
                  <>
                    <button
                      type="button"
                      onClick={() => saveEdit(a.id)}
                      style={{ ...btn, padding: "4px 10px", fontSize: "var(--fs-xs, 12px)", marginRight: 6 }}
                    >
                      Save account
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      style={{
                        background: "transparent",
                        color: "#716c5f",
                        border: "none",
                        fontSize: "var(--fs-xs, 12px)",
                        cursor: "pointer",
                      }}
                    >
                      Cancel
                    </button>
                  </>
                ) : (
                  <RowMenu
                    label={`Account options: ${a.name}`}
                    items={menuItems(a)}
                  />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div style={{ marginTop: 12 }}>
        {adding ? (
          <form onSubmit={saveAdd} style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              style={{ ...input, width: 200 }}
              value={newName}
              placeholder="Account name"
              onChange={(e) => setNewName(e.target.value)}
              required
            />
            <select
              style={{ ...input, width: 96 }}
              aria-label="Account currency"
              value={newCurrency}
              onChange={(e) => setNewCurrency(e.target.value)}
            >
              <option value="IDR">IDR</option>
              <option value="USD">USD</option>
            </select>
            <button className="tap44" style={btn} type="submit">
              Add account
            </button>
            <button
              type="button"
              onClick={() => setAdding(false)}
              style={{
                background: "transparent",
                color: "#716c5f",
                border: "none",
                fontSize: "var(--fs-xs, 12px)",
                cursor: "pointer",
              }}
            >
              Discard new account
            </button>
          </form>
        ) : (
          <button type="button" className="tap44" style={btn} onClick={() => setAdding(true)}>
            Add account
          </button>
        )}
      </div>

      {error && (
        <div role="alert" style={{ color: tokens.color.terracottaText, fontSize: "var(--fs-xs, 12px)", marginTop: 8 }}>
          {error}
        </div>
      )}

      {deleteFlow.stage === "confirm" && (
        <ConfirmDialog
          message="Delete this account? This can't be undone."
          confirmLabel="Delete account"
          onCancel={() => setDeleteFlow({ stage: "idle" })}
          onConfirm={() => confirmDelete(deleteFlow.account)}
        />
      )}

      {deleteFlow.stage === "reassign" && (
        <ConfirmDialog
          message={`${deleteFlow.affectedCount} transactions use this account. Choose a destination account to reassign them, or cancel.`}
          confirmLabel="Reassign & delete"
          onCancel={() => setDeleteFlow({ stage: "idle" })}
          onConfirm={confirmReassignDelete}
          confirmDisabled={deleteFlow.targetId === ""}
        >
          {deleteFlow.targetId === "" ? (
            <p style={{ fontSize: "var(--fs-xs, 12px)", margin: 0, color: tokens.color.terracottaText }}>
              No other {ccy(deleteFlow.account)} account to move these records to.
            </p>
          ) : (
            <select
              style={input}
              aria-label="Destination account"
              value={deleteFlow.targetId}
              onChange={(e) =>
                setDeleteFlow({ ...deleteFlow, targetId: e.target.value })
              }
            >
              {reassignCandidates(deleteFlow.account).map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          )}
        </ConfirmDialog>
      )}

      {leaving && (
        <ConfirmDialog
          message={`Leave ${leaving.name}?`}
          confirmLabel="Leave account"
          cancelLabel="Stay on account"
          onCancel={() => setLeaving(null)}
          onConfirm={() => confirmLeave(leaving)}
        >
          <p style={{ fontSize: "var(--fs-body, 14px)", margin: 0, color: tokens.color.muted3 }}>
            {leaveBody(leaving.owner_username, leaving.current_balance)}
          </p>
          {leaveError && (
            <div role="alert" style={{ fontSize: "var(--fs-xs, 12px)", color: tokens.color.terracottaText, marginTop: 8 }}>
              {leaveError}
            </div>
          )}
        </ConfirmDialog>
      )}

      {sharingAccount && (
        <ShareDialog
          account={sharingAccount}
          people={people}
          onClose={() => setSharingAccount(null)}
          onChanged={onChanged}
          onStale={stale}
        />
      )}

      {adjustingAccount && (
        <AdjustBalanceModal
          account={adjustingAccount}
          onClose={() => setAdjustingAccount(null)}
          onChanged={onChanged}
        />
      )}
    </section>
  );
}
