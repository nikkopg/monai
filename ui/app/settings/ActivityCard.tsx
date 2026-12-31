"use client";

import { useEffect, useRef, useState } from "react";

import { tokens, card } from "../styles";
import Skeleton, { Bone } from "../components/Skeleton";
import { small, errText, rowBtn, errDetail } from "./mcpShared";
import { fmtWhen } from "./PeopleCard";

// ---------------------------------------------------------------------------
// Settings "Activity" card (phase 51, plan 08; contract: 51-UI-SPEC.md "Activity
// card", D-16, D-22). Admin only (hiding is cosmetic, the backend 403 is the
// control). The newest 100 server sentences with a date, replaced (not appended)
// on every refetch; refreshKey changes when the People card changed something.
// The sentences never carry an account name or an amount, so they render as-is.
// ---------------------------------------------------------------------------

type Entry = { at: string; sentence: string };

export default function ActivityCard({ refreshKey }: { refreshKey: number }) {
  const [rows, setRows] = useState<Entry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0); // a slow earlier reply must not overwrite a newer one

  async function load(): Promise<void> {
    const mine = ++seq.current;
    try {
      const r = await fetch("/api/admin/activity");
      if (!r.ok) {
        const detail = await errDetail(r);
        if (mine === seq.current) setError(detail);
        return;
      }
      const body: Entry[] = await r.json();
      if (mine !== seq.current) return;
      setRows(body);
      setError(null);
    } catch {
      if (mine === seq.current) setError("Network error");
    }
  }

  useEffect(() => {
    void load();
  }, [refreshKey]);

  return (
    <div style={card} data-testid="activity-card">
      <h2 style={{ fontSize: "var(--fs-h3, 15px)", fontWeight: 600, margin: "0 0 4px" }}>Activity</h2>
      <div style={{ ...small, marginBottom: 16 }}>
        Invites, reset links, deactivations and sharing changes, newest first. Shows the last 100.
      </div>
      <div aria-busy={rows === null && error === null}>
        {error !== null ? (
          <div role="alert" style={{ ...errText, display: "flex", flexDirection: "column", gap: 8, alignItems: "flex-start" }}>
            <span>{`Couldn't load the activity: ${error}.`}</span>
            <button type="button" style={rowBtn} className="coarse-tap" onClick={() => void load()}>
              Try again
            </button>
          </div>
        ) : rows === null ? (
          <Skeleton label="Loading activity" style={{ display: "grid", gap: 10 }}>
            <Bone w="70%" h={14} />
            <Bone w="55%" h={14} />
            <Bone w="62%" h={14} />
          </Skeleton>
        ) : rows.length === 0 ? (
          <div style={small}>Nothing has happened yet. Invites, reset links and sharing changes will show up here.</div>
        ) : (
          <ul aria-label="Activity" style={{ margin: 0, padding: 0, listStyle: "none" }}>
            {rows.map((e, n) => (
              <li
                key={`${e.at}-${n}`}
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: "4px 16px",
                  padding: "8px 0",
                  borderTop: n === 0 ? undefined : `1px solid ${tokens.color.borderInner}`,
                }}
              >
                <span style={{ flex: "0 0 144px", fontSize: "var(--fs-xs, 12px)", lineHeight: 1.5, color: tokens.color.muted3 }}>
                  {fmtWhen(e.at)}
                </span>
                <span style={{ flex: "1 1 200px", fontSize: "var(--fs-body, 14px)", lineHeight: 1.5, overflowWrap: "anywhere" }}>
                  {e.sentence}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
