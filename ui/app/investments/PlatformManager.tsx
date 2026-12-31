"use client";

import { useState } from "react";

import { tokens, card, input, btn } from "../styles";
import { sectionTitle } from "./sectionStyles";
import RowMenu from "../components/RowMenu";
import ConfirmDialog from "../overview/ConfirmDialog";
import { extractDetail } from "../lib/api";

// ---------------------------------------------------------------------------
// PlatformManager — list platforms with inline edit + delete (D-12).
// Rendered on the Settings page (section id "platforms"), not on Investments.
// Direct structural mirror of ../overview/AccountManager.tsx; the only
// entity-shape difference is the optional `kind` label alongside `name`.
// Delete flow:
//   1. ConfirmDialog "Delete this platform? This can't be undone."
//   2. DELETE /api/platforms/{id}
//   3. If 422 with detail.affected_count -> swap the dialog content for a
//      destination-platform <select> + reassign copy.
//   4. On confirming the destination, re-issue DELETE with ?reassign_to=.
// ---------------------------------------------------------------------------

export type Platform = { id: number; name: string; kind: string | null; currency?: string };

const CCY_HINT =
  "Starting currency for new tickers on this platform. Positions you already hold keep theirs.";

type Props = {
  platforms: Platform[];
  onChanged: () => void;
  // false while the caller has no list yet, so nothing claims it is empty.
  loaded?: boolean;
};

type DeleteFlowState =
  | { stage: "idle" }
  | { stage: "confirm"; platform: Platform }
  | { stage: "reassign"; platform: Platform; affectedCount: number; targetId: string };

export default function PlatformManager({ platforms, onChanged, loaded = true }: Props) {
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [editKind, setEditKind] = useState("");
  const [editCcy, setEditCcy] = useState("IDR");
  const [adding, setAdding] = useState(false);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState("");
  const [newCcy, setNewCcy] = useState("IDR");
  const [error, setError] = useState<string | null>(null);
  const [deleteFlow, setDeleteFlow] = useState<DeleteFlowState>({ stage: "idle" });

  async function saveAdd(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const r = await fetch("/api/platforms", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: newName, kind: newKind || null, currency: newCcy }),
      });
      if (r.ok) {
        setNewName("");
        setNewKind("");
        setNewCcy("IDR");
        setAdding(false);
        onChanged();
      } else {
        const detail = await extractDetail(r);
        setError(`Couldn't save platform: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setError(
        `Couldn't save platform: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  async function saveEdit(id: number) {
    setError(null);
    try {
      const r = await fetch(`/api/platforms/${id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: editName, kind: editKind || null, currency: editCcy }),
      });
      if (r.ok) {
        setEditingId(null);
        onChanged();
      } else {
        const detail = await extractDetail(r);
        setError(`Couldn't save platform: ${detail}. Nothing was changed.`);
      }
    } catch (e) {
      setError(
        `Couldn't save platform: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
    }
  }

  async function confirmDelete(platform: Platform) {
    setError(null);
    try {
      const r = await fetch(`/api/platforms/${platform.id}`, { method: "DELETE" });
      if (r.ok) {
        setDeleteFlow({ stage: "idle" });
        onChanged();
        return;
      }
      // Only the "holdings use this platform" 422 carries a count and opens the
      // reassign dialog; any other 422 reads inline.
      const errBody = r.status === 422 ? await r.clone().json().catch(() => null) : null;
      const affectedCount = errBody?.detail?.affected_count;
      if (typeof affectedCount === "number") {
        const otherPlatforms = platforms.filter((p) => p.id !== platform.id);
        setDeleteFlow({
          stage: "reassign",
          platform,
          affectedCount,
          targetId: otherPlatforms[0] ? String(otherPlatforms[0].id) : "",
        });
        return;
      }
      const detail = await extractDetail(r);
      setError(`Couldn't save platform: ${detail}. Nothing was changed.`);
      setDeleteFlow({ stage: "idle" });
    } catch (e) {
      setError(
        `Couldn't save platform: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
      setDeleteFlow({ stage: "idle" });
    }
  }

  async function confirmReassignDelete() {
    if (deleteFlow.stage !== "reassign") return;
    const { platform, targetId } = deleteFlow;
    setError(null);
    try {
      const r = await fetch(
        `/api/platforms/${platform.id}?reassign_to=${targetId}`,
        { method: "DELETE" }
      );
      if (r.ok) {
        setDeleteFlow({ stage: "idle" });
        onChanged();
      } else {
        const detail = await extractDetail(r);
        setError(`Couldn't save platform: ${detail}. Nothing was changed.`);
        setDeleteFlow({ stage: "idle" });
      }
    } catch (e) {
      setError(
        `Couldn't save platform: ${
          e instanceof Error ? e.message : "Network error"
        }. Nothing was changed.`
      );
      setDeleteFlow({ stage: "idle" });
    }
  }

  const reassignTargetName =
    deleteFlow.stage === "reassign"
      ? platforms.find((p) => String(p.id) === deleteFlow.targetId)?.name ?? ""
      : "";

  return (
    <section id="platforms" style={card}>
      <h2 style={{ ...sectionTitle, marginBottom: 12 }}>Platforms</h2>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "var(--fs-body, 13px)" }}>
        <tbody>
          {platforms.map((p) => (
            <tr key={p.id} style={{ borderTop: "1px solid #e7e1d5" }}>
              <td style={{ padding: "8px 4px", overflowWrap: "anywhere" }}>
                {editingId === p.id ? (
                  <>
                    <input
                      style={input}
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                    />
                    <input
                      style={{ ...input, width: 160, marginLeft: 8 }}
                      value={editKind}
                      placeholder="e.g. brokerage, crypto app"
                      onChange={(e) => setEditKind(e.target.value)}
                    />
                    <select
                      aria-label="Platform currency"
                      title={CCY_HINT}
                      style={{ ...input, width: 80, marginLeft: 8 }}
                      value={editCcy}
                      onChange={(e) => setEditCcy(e.target.value)}
                    >
                      <option value="IDR">IDR</option>
                      <option value="USD">USD</option>
                    </select>
                  </>
                ) : (
                  <>
                    {p.name}
                    {p.kind && (
                      <span style={{ color: tokens.color.muted3, fontSize: "var(--fs-xs, 12px)", marginLeft: 8 }}>
                        {p.kind}
                      </span>
                    )}
                  </>
                )}
              </td>
              <td style={{ padding: "8px 4px", textAlign: "right", whiteSpace: "nowrap" }}>
                {editingId === p.id ? (
                  <>
                    <button
                      type="button"
                      onClick={() => saveEdit(p.id)}
                      style={{ ...btn, padding: "4px 10px", fontSize: "var(--fs-xs, 12px)", marginRight: 6 }}
                    >
                      Save platform
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      style={{
                        background: "transparent",
                        color: tokens.color.muted3,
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
                    label={`Platform options: ${p.name}`}
                    items={[
                      {
                        label: "Edit",
                        onSelect: () => {
                          setEditingId(p.id);
                          setEditName(p.name);
                          setEditKind(p.kind ?? "");
                          setEditCcy(p.currency ?? "IDR");
                        },
                      },
                      {
                        label: "Delete",
                        destructive: true,
                        onSelect: () => setDeleteFlow({ stage: "confirm", platform: p }),
                      },
                    ]}
                  />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {loaded && platforms.length === 0 && !adding && (
        <div style={{ color: tokens.color.muted3, fontSize: "var(--fs-body, 13px)", marginTop: 8 }}>
          No platforms yet. Add one, such as your broker or crypto app, then add what you hold there.
        </div>
      )}

      <div style={{ marginTop: 12 }}>
        {adding ? (
          <form onSubmit={saveAdd} style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <input
              style={{ ...input, width: 200 }}
              value={newName}
              aria-label="Platform name"
              placeholder="Platform name"
              onChange={(e) => setNewName(e.target.value)}
              required
            />
            <input
              style={{ ...input, width: 160 }}
              value={newKind}
              aria-label="Platform type"
              placeholder="e.g. brokerage, crypto app"
              onChange={(e) => setNewKind(e.target.value)}
            />
            <select
              aria-label="New platform currency"
              title={CCY_HINT}
              style={{ ...input, width: 80 }}
              value={newCcy}
              onChange={(e) => setNewCcy(e.target.value)}
            >
              <option value="IDR">IDR</option>
              <option value="USD">USD</option>
            </select>
            <button className="tap44" style={btn} type="submit">
              Add platform
            </button>
            <button
              type="button"
              onClick={() => setAdding(false)}
              style={{
                background: "transparent",
                color: tokens.color.muted3,
                border: "none",
                fontSize: "var(--fs-xs, 12px)",
                cursor: "pointer",
              }}
            >
              Cancel
            </button>
          </form>
        ) : (
          <button type="button" className="tap44" style={btn} onClick={() => setAdding(true)}>
            Add platform
          </button>
        )}
      </div>

      {error && (
        <div role="alert" style={{ color: tokens.color.terracottaText, fontSize: "var(--fs-xs, 12px)", marginTop: 8, overflowWrap: "anywhere" }}>
          {error}
        </div>
      )}

      {deleteFlow.stage === "confirm" && (
        <ConfirmDialog
          message="Delete this platform? This can't be undone."
          confirmLabel="Delete"
          onCancel={() => setDeleteFlow({ stage: "idle" })}
          onConfirm={() => confirmDelete(deleteFlow.platform)}
        />
      )}

      {deleteFlow.stage === "reassign" && (
        <ConfirmDialog
          message={`${deleteFlow.affectedCount} holdings use this platform. Choose a destination platform to reassign them, or cancel.`}
          confirmLabel="Reassign & delete"
          onCancel={() => setDeleteFlow({ stage: "idle" })}
          onConfirm={confirmReassignDelete}
        >
          <select
            style={input}
            value={deleteFlow.targetId}
            onChange={(e) =>
              setDeleteFlow({ ...deleteFlow, targetId: e.target.value })
            }
          >
            {platforms
              .filter((p) => p.id !== deleteFlow.platform.id)
              .map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
          </select>
          {reassignTargetName && (
            <p style={{ color: tokens.color.muted3, fontSize: "var(--fs-xs, 12px)", margin: "8px 0 0" }}>
              Reassign {deleteFlow.affectedCount} holdings to &quot;{reassignTargetName}&quot;
              and delete &quot;{deleteFlow.platform.name}&quot;?
            </p>
          )}
        </ConfirmDialog>
      )}
    </section>
  );
}
