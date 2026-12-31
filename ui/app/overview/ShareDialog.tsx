"use client";

import { useEffect, useId, useRef, useState } from "react";
import type { CSSProperties } from "react";

import { input, label, notice, tokens } from "../styles";
import { extractDetail } from "../lib/api";
import { netWorthSentence, previewBalanceLine, recordsLabel, removeNetWorthLine } from "../lib/share";
import ConfirmDialog from "./ConfirmDialog";
import type { Account, Person } from "./AccountManager";

// ---------------------------------------------------------------------------
// ShareDialog — the owner's share / manage / stop-sharing dialog (SHARE-01,
// SHARE-03, SHARE-07, Phase 49 UI-SPEC "Share dialog"). Built on ConfirmDialog.
// Picking a person fetches an impact preview from the backend (the account's
// own balance and record count; never the person's other accounts) and keeps
// Share disabled until the preview for *that* pick has loaded. The backend
// re-checks every action; this dialog is convenience, not the control.
// ---------------------------------------------------------------------------

type Member = { id: number; username: string; is_active?: boolean };
type Members = { owner: Member; members: Member[] };

type Preview = {
  currency: string;
  balance: number | string;
  balance_idr: number | string | null;
  record_count: number;
};
export type PreviewState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error" }
  | { status: "ready"; forUser: number; data: Preview };

const small: CSSProperties = { fontSize: "var(--fs-xs, 12px)", lineHeight: 1.5 };
const textBtn: CSSProperties = {
  background: "transparent",
  border: "none",
  cursor: "pointer",
  color: tokens.color.muted3,
  padding: "0 4px",
  ...small,
};
const row: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  gap: 8,
  minHeight: 44,
  borderTop: `1px solid ${tokens.color.borderInner}`,
  fontSize: "var(--fs-body, 14px)",
  overflowWrap: "anywhere",
};

// Fetches the impact preview for one person; a newer pick (or a closed dialog)
// discards an older response, so a stale figure is never shown for the wrong
// person (T-49-32).
function useImpactPreview(accountId: number, userId: number | null, action: "add" | "remove") {
  const [state, setState] = useState<PreviewState>({ status: "idle" });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (userId === null) {
      setState({ status: "idle" });
      return;
    }
    let stale = false;
    setState({ status: "loading" });
    fetch(`/api/accounts/${accountId}/members/preview?user_id=${userId}&action=${action}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then((data: Preview) => !stale && setState({ status: "ready", forUser: userId, data }))
      .catch(() => !stale && setState({ status: "error" }));
    return () => {
      stale = true;
    };
  }, [accountId, userId, action, attempt]);
  // A preview only counts for the person it was fetched for.
  const ready = state.status === "ready" && state.forUser === userId;
  return { state, ready, retry: () => setAttempt((n) => n + 1) };
}

export function ImpactPreview({
  state,
  name,
  account,
  action,
  onRetry,
}: {
  state: PreviewState;
  name: string;
  account: string;
  action: "add" | "remove";
  onRetry: () => void;
}) {
  let body = null;
  if (state.status === "loading") {
    body = <div style={{ ...small, color: tokens.color.muted3 }}>Checking what this changes…</div>;
  } else if (state.status === "error") {
    body = (
      <div role="alert" style={{ ...small, color: tokens.color.terracottaText }}>
        Couldn&apos;t work out what this changes. Try again.{" "}
        <button type="button" className="tap44" style={{ ...textBtn, color: tokens.color.terracottaText, textDecoration: "underline" }} onClick={onRetry}>
          Try again
        </button>
      </div>
    );
  } else if (state.status === "ready") {
    const { currency, record_count } = state.data;
    const balance = Number(state.data.balance);
    const idr = state.data.balance_idr === null ? null : Number(state.data.balance_idr);
    const rows: [string, string][] = [
      ["Balance", previewBalanceLine(currency, balance, idr)],
      ["Records", recordsLabel(record_count)],
      ["Net worth", action === "add" ? netWorthSentence(name, idr, "add") : removeNetWorthLine(account, name, idr)],
    ];
    body = (
      <div style={{ ...notice, padding: "8px 16px", display: "grid", gap: 8 }}>
        {rows.map(([k, v]) => (
          <div key={k}>
            <div style={{ ...small, color: tokens.color.muted2, marginBottom: 4 }}>{k}</div>
            <div style={{ fontSize: "var(--fs-body, 14px)", fontVariantNumeric: "tabular-nums", overflowWrap: "anywhere" }}>{v}</div>
          </div>
        ))}
        <div style={{ ...small, color: tokens.color.muted3 }}>
          {action === "add"
            ? `${name} will be able to add, edit and delete records and adjust the balance. Only you can rename the account, delete it or change who it's shared with.`
            : `Records ${name} added stay in the account.`}
        </div>
      </div>
    );
  }
  return (
    <div aria-live="polite" style={{ marginTop: body ? 16 : 0 }}>
      {body}
    </div>
  );
}

// The second dialog: confirm stays disabled until the remove preview has loaded.
function StopSharing({
  account,
  who,
  onKeep,
  onDone,
  onStale,
}: {
  account: Account;
  who: Member;
  onKeep: () => void;
  onDone: (after: Members | null) => void;
  onStale: () => void;
}) {
  const { state, ready, retry } = useImpactPreview(account.id, who.id, "remove");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function stop() {
    if (!ready || pending) return;
    setPending(true);
    setError(null);
    try {
      const r = await fetch(`/api/accounts/${account.id}/members/${who.id}`, { method: "DELETE" });
      if (r.ok) return onDone((await r.json().catch(() => null)) as Members | null);
      if (r.status === 404) return onStale();
      setError(`Couldn't stop sharing: ${await extractDetail(r)}. Nothing was changed.`);
    } catch (e) {
      setError(`Couldn't stop sharing: ${e instanceof Error ? e.message : "Network error"}. Nothing was changed.`);
    }
    setPending(false);
  }

  return (
    <ConfirmDialog
      message={`Stop sharing ${account.name} with ${who.username}?`}
      confirmLabel={pending ? "Stopping…" : "Stop sharing"}
      cancelLabel="Keep sharing"
      confirmDisabled={!ready || pending}
      onCancel={onKeep}
      onConfirm={stop}
    >
      <ImpactPreview state={state} name={who.username} account={account.name} action="remove" onRetry={retry} />
      {error && (
        <div role="alert" style={{ ...small, color: tokens.color.terracottaText, marginTop: 8 }}>
          {error}
        </div>
      )}
    </ConfirmDialog>
  );
}

type Props = {
  account: Account;
  people: Person[];
  onClose: () => void;
  onChanged: () => void;
  onStale: () => void; // the account answered 404: the caller says so and refreshes
};

export default function ShareDialog({ account, people, onClose, onChanged, onStale }: Props) {
  const [members, setMembers] = useState<Members | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [pick, setPick] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<{ text: string; ok: boolean } | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const pickRef = useRef<HTMLSelectElement>(null);
  const pickId = useId();

  const pickUser = pick === "" ? null : Number(pick);
  const { state, ready, retry } = useImpactPreview(account.id, pickUser, "add");
  const chosen = people.find((p) => p.id === pickUser)?.username ?? "";

  useEffect(() => {
    fetch(`/api/accounts/${account.id}/members`)
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
      .then(setMembers)
      .catch((s) => (s === 404 ? onStale() : setLoadFailed(true)));
    // Once per open dialog.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account.id]);

  // The picker only exists once the list has loaded, so the open-time focus
  // (ConfirmDialog initialFocus) lands here instead.
  const loaded = members !== null;
  useEffect(() => {
    if (loaded) pickRef.current?.focus();
  }, [loaded]);

  const onAccount = new Set((members?.members ?? []).map((m) => m.id));
  const candidates = people.filter((p) => !onAccount.has(p.id));
  const focusPicker = () => setTimeout(() => pickRef.current?.focus(), 0);

  async function share() {
    if (!ready || pending || pickUser === null) return;
    setPending(true);
    setError(null);
    setStatus(null);
    try {
      // No preview token: the preview is advice, the backend re-checks everything.
      const r = await fetch(`/api/accounts/${account.id}/members`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: pickUser }),
      });
      if (r.ok) {
        setMembers(await r.json());
        setPick("");
        setStatus({ text: `Shared with ${chosen}.`, ok: true });
        onChanged();
        focusPicker();
      } else if (r.status === 404) {
        onStale();
      } else {
        setError(`Couldn't share: ${await extractDetail(r)}. Nothing was changed.`);
      }
    } catch (e) {
      setError(`Couldn't share: ${e instanceof Error ? e.message : "Network error"}. Nothing was changed.`);
    }
    setPending(false);
  }

  function stopped(who: Member, after: Members | null) {
    if (after?.members) setMembers(after);
    else setMembers((m) => m && { ...m, members: m.members.filter((x) => x.id !== who.id) });
    setRemoving(null);
    setError(null);
    setStatus({ text: `Stopped sharing with ${who.username}.`, ok: false });
    onChanged();
    focusPicker();
  }

  return (
    <>
      <ConfirmDialog
        message={`Sharing for ${account.name}`}
        confirmLabel={pending ? "Sharing…" : "Share account"}
        cancelLabel="Close sharing"
        confirmTone="primary"
        confirmDisabled={!ready || pending}
        initialFocus={pickRef}
        onCancel={onClose}
        onConfirm={share}
      >
        {members ? (
          <div>
            <div style={{ ...row, borderTop: "none" }}>
              <span>
                <strong style={{ fontWeight: 600 }}>{members.owner.username}</strong>{" "}
                <span style={{ ...small, fontWeight: 600, color: tokens.color.muted3, marginLeft: 4 }}>Owner</span>
              </span>
            </div>
            {members.members.map((m) => (
              <div key={m.id} style={row}>
                <span>
                  <span style={{ fontWeight: 600 }}>{m.username}</span>
                  {m.is_active === false && (
                    <span style={{ ...small, fontWeight: 600, color: tokens.color.muted3, marginLeft: 4 }}> Inactive</span>
                  )}
                </span>
                <button
                  type="button"
                  className="tap44"
                  style={{ ...textBtn, color: tokens.color.terracottaText }}
                  aria-label={`Remove ${m.username} from ${account.name}`}
                  onClick={() => setRemoving(m)}
                >
                  Remove {m.username}
                </button>
              </div>
            ))}
            {members.members.length === 0 && (
              <div style={{ ...small, color: tokens.color.muted3, borderTop: `1px solid ${tokens.color.borderInner}`, paddingTop: 8 }}>
                Not shared with anyone yet.
              </div>
            )}
          </div>
        ) : loadFailed ? (
          <div role="alert" style={{ ...small, color: tokens.color.terracottaText }}>
            Couldn&apos;t load who has access. Close this and try again.
          </div>
        ) : (
          <div style={{ ...small, color: tokens.color.muted3 }}>Loading…</div>
        )}

        {members && (
          <div style={{ marginTop: 16 }}>
            {candidates.length === 0 ? (
              <div style={{ ...small, color: tokens.color.muted3 }}>
                {people.length === 0 ? "There is no one else on this monai yet." : "Everyone on this monai already has access."}
              </div>
            ) : (
              <>
                <label htmlFor={pickId} style={label}>
                  Add someone
                </label>
                <select
                  id={pickId}
                  ref={pickRef}
                  style={{ ...input, minHeight: 44, fontSize: 16 }}
                  value={pick}
                  onChange={(e) => {
                    setPick(e.target.value);
                    setError(null);
                    setStatus(null);
                  }}
                >
                  <option value="">Choose a person</option>
                  {candidates.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.username}
                    </option>
                  ))}
                </select>
              </>
            )}
          </div>
        )}

        <ImpactPreview state={state} name={chosen} account={account.name} action="add" onRetry={retry} />

        {error && (
          <div role="alert" style={{ ...small, color: tokens.color.terracottaText, marginTop: 8 }}>
            {error}
          </div>
        )}
        {status && (
          <div role="status" style={{ ...small, color: status.ok ? tokens.color.green : tokens.color.muted3, marginTop: 8 }}>
            {status.text}
          </div>
        )}
      </ConfirmDialog>

      {removing && (
        <StopSharing
          account={account}
          who={removing}
          onKeep={() => setRemoving(null)}
          onDone={(after) => stopped(removing, after)}
          onStale={onStale}
        />
      )}
    </>
  );
}
