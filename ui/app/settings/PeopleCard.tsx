"use client";

import { useEffect, useRef, useState } from "react";

import { tokens, card } from "../styles";
import Skeleton, { Bone } from "../components/Skeleton";
import ConfirmDialog from "../overview/ConfirmDialog";
import {
  body14,
  small,
  errText,
  hint,
  rowBtn,
  primaryBtn,
  dimmed,
  chipBase,
  chipNeutral,
  chipWarm,
  warmBox,
  panelHeading,
  errDetail,
} from "./mcpShared";

// ---------------------------------------------------------------------------
// Settings "People" card (phase 51, plan 07; contract: 51-UI-SPEC.md "People
// card", D-22). Admin only (hiding is cosmetic, the backend 403 is the control).
// Shows names and sign-in times, never anyone's money. A one-time link (invite
// or reset) lives only in component state and in the read-only field's value
// while its panel is open; closing the panel drops it.
// ---------------------------------------------------------------------------

export type Person = {
  id: number;
  username: string;
  display_name: string | null;
  is_admin: boolean;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
};

export type Invite = { id: number; created_at: string; expires_at: string };

// userId is set for a reset link: that row's Reset link button gets focus back on close.
type LinkPanel = { kind: "invite" | "reset"; token: string; name?: string; userId?: number; copied: boolean };

/** "3 Mar 1995, 14:05" in the browser's time zone. */
export function fmtWhen(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const nameOf = (p: Person) => p.display_name || p.username;

const byAdminThenName = (a: Person, b: Person) =>
  Number(b.is_admin) - Number(a.is_admin) || nameOf(a).toLowerCase().localeCompare(nameOf(b).toLowerCase());

export default function PeopleCard({ onChanged }: { onChanged: () => void }) {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [listError, setListError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [panel, setPanel] = useState<LinkPanel | null>(null);
  const [creating, setCreating] = useState(false);
  const [createErr, setCreateErr] = useState("");
  const [copyErr, setCopyErr] = useState(false);
  const [busy, setBusy] = useState<string | null>(null); // "reset:2" | "reactivate:4" | "revoke:7"
  const [rowErr, setRowErr] = useState<Record<string, string>>({});
  const [confirm, setConfirm] = useState<Person | null>(null);
  const [confirmErr, setConfirmErr] = useState("");

  const inviteBtn = useRef<HTMLButtonElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const btns = useRef(new Map<string, HTMLButtonElement>()); // "reset:id" | "deactivate:id" | "reactivate:id" | "revoke:id"
  const pending = useRef<(() => boolean) | null>(null);

  async function loadAll(): Promise<void> {
    try {
      const [u, i] = await Promise.all([fetch("/api/admin/users"), fetch("/api/admin/invites")]);
      const bad = !u.ok ? u : !i.ok ? i : null;
      if (bad) {
        setListError(await errDetail(bad));
        return;
      }
      setPeople(await u.json());
      setInvites(await i.json());
      setListError(null);
    } catch {
      setListError("Network error");
    }
  }

  useEffect(() => {
    void loadAll();
  }, []);

  // Hand focus on once its target exists (the control may not have rendered yet).
  useEffect(() => {
    if (pending.current?.()) pending.current = null;
  });

  // The link field takes focus with its text selected when a panel opens.
  const hasPanel = panel !== null;
  useEffect(() => {
    if (hasPanel) {
      field.current?.focus();
      field.current?.select();
    }
  }, [hasPanel]);

  const focusBtn = (k: string) => {
    pending.current = () => {
      const el = btns.current.get(k);
      el?.focus();
      return !!el;
    };
  };
  const focusInvite = () => {
    pending.current = () => {
      inviteBtn.current?.focus();
      return !!inviteBtn.current;
    };
  };

  /** A status message replaces the last one; every action clears it first. */
  const begin = () => {
    setStatus("");
    setRowErr({});
    setCreateErr("");
  };

  function closePanel() {
    if (panel?.userId !== undefined) focusBtn(`reset:${panel.userId}`);
    else focusInvite();
    setPanel(null);
    setCopyErr(false);
  }

  async function post(url: string): Promise<{ body?: any; fail?: string }> {
    try {
      const r = await fetch(url, { method: "POST" });
      return r.ok ? { body: await r.json() } : { fail: await errDetail(r) };
    } catch {
      return { fail: "Network error" };
    }
  }

  const replaceRow = (row: Person) => setPeople((l) => l && l.map((p) => (p.id === row.id ? row : p)));

  async function invite() {
    if (creating) return;
    setCreating(true);
    begin();
    const { body, fail } = await post("/api/admin/invites");
    if (fail) setCreateErr(`Couldn't make the invite: ${fail}. Nothing was changed.`);
    else {
      setPanel({ kind: "invite", token: body.token, copied: false });
      onChanged();
      void loadAll();
    }
    setCreating(false);
  }

  async function resetLink(p: Person) {
    if (busy) return;
    setBusy(`reset:${p.id}`);
    begin();
    const { body, fail } = await post(`/api/admin/users/${p.id}/reset-link`);
    if (fail) setRowErr({ [p.id]: `Couldn't make the reset link for ${nameOf(p)}: ${fail}. Nothing was changed.` });
    else {
      setPanel({ kind: "reset", token: body.token, name: nameOf(p), userId: p.id, copied: false });
      onChanged();
    }
    setBusy(null);
  }

  async function deactivate(p: Person) {
    if (busy) return;
    setBusy(`deactivate:${p.id}`);
    setConfirmErr("");
    const { body, fail } = await post(`/api/admin/users/${p.id}/deactivate`);
    if (fail) setConfirmErr(`Couldn't deactivate ${nameOf(p)}: ${fail}. Nothing was changed.`);
    else {
      replaceRow(body);
      setConfirm(null);
      // their unused reset links are gone, so an open panel for them goes too
      setPanel((cur) => (cur?.userId === p.id ? null : cur));
      focusBtn(`reactivate:${p.id}`);
      setStatus(`${nameOf(p)} is deactivated.`);
      onChanged();
    }
    setBusy(null);
  }

  async function reactivate(p: Person) {
    if (busy) return;
    setBusy(`reactivate:${p.id}`);
    begin();
    const { body, fail } = await post(`/api/admin/users/${p.id}/reactivate`);
    if (fail) setRowErr({ [p.id]: `Couldn't reactivate ${nameOf(p)}: ${fail}. Nothing was changed.` });
    else {
      replaceRow(body);
      focusBtn(`reset:${p.id}`);
      setStatus(`${nameOf(p)} is active again. They can sign in with their old password, or send them a reset link.`);
      onChanged();
    }
    setBusy(null);
  }

  async function revoke(i: Invite, order: Invite[]) {
    if (busy) return;
    setBusy(`revoke:${i.id}`);
    begin();
    let fail = "";
    let gone = false;
    try {
      const r = await fetch(`/api/admin/invites/${i.id}`, { method: "DELETE" });
      if (r.status === 404) gone = true;
      else if (!r.ok) fail = await errDetail(r);
    } catch {
      fail = "Network error";
    }
    if (fail) setRowErr({ [`i${i.id}`]: `Couldn't revoke the invite: ${fail}. Nothing was changed.` });
    else if (gone) {
      setStatus("That invite was already used or has expired. The list has been refreshed.");
      await loadAll();
    } else {
      const at = order.findIndex((x) => x.id === i.id);
      const near = order[at + 1] ?? order[at - 1];
      if (near) focusBtn(`revoke:${near.id}`);
      else focusInvite();
      setInvites((l) => l.filter((x) => x.id !== i.id));
      setStatus("Invite revoked. Its link no longer works.");
      onChanged();
    }
    setBusy(null);
  }

  async function copy(p: LinkPanel) {
    setCopyErr(false);
    try {
      await navigator.clipboard.writeText(link(p));
      setPanel({ ...p, copied: true });
    } catch {
      field.current?.focus();
      field.current?.select();
      setCopyErr(true);
    }
  }

  const link = (p: LinkPanel) => `${window.location.origin}/${p.kind === "invite" ? "invite" : "reset"}/${p.token}`;

  const reg = (k: string) => (el: HTMLButtonElement | null) => {
    if (el) btns.current.set(k, el);
    else btns.current.delete(k);
  };

  function renderRow(p: Person, i: number) {
    return (
      <li
        key={p.id}
        data-testid="people-row"
        data-user={p.username}
        style={{
          listStyle: "none",
          padding: "16px 0",
          borderTop: i === 0 ? "none" : `1px solid ${tokens.color.borderInner}`,
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 8,
        }}
      >
        <div style={{ flex: "1 1 200px", minWidth: 0 }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
            <span style={{ ...body14, fontWeight: 600, color: tokens.color.ink, overflowWrap: "anywhere" }}>
              {nameOf(p)}
            </span>
            <span
              data-testid="people-chip"
              style={
                p.is_admin
                  ? chipWarm
                  : p.is_active
                    ? { ...chipBase, background: tokens.color.tintGreen }
                    : chipNeutral
              }
            >
              {p.is_admin ? "Admin" : p.is_active ? "Active" : "Inactive"}
            </span>
          </div>
          <div style={{ ...small, marginTop: 4, overflowWrap: "anywhere" }}>
            {`${p.username} · ${p.last_login_at ? `Last signed in ${fmtWhen(p.last_login_at)}` : "Hasn't signed in yet"}`}
          </div>
        </div>
        {!p.is_admin && (
          <span style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {p.is_active ? (
              <>
                <button
                  type="button"
                  ref={reg(`reset:${p.id}`)}
                  style={{ ...rowBtn, ...dimmed(busy === `reset:${p.id}` || hasPanel) }}
                  className="coarse-tap"
                  aria-label={`Reset link for ${p.username}`}
                  disabled={hasPanel}
                  title={hasPanel ? "Close the link above first" : undefined}
                  onClick={() => void resetLink(p)}
                >
                  {busy === `reset:${p.id}` ? "Making the link…" : "Reset link"}
                </button>
                <button
                  type="button"
                  ref={reg(`deactivate:${p.id}`)}
                  style={rowBtn}
                  className="coarse-tap"
                  aria-label={`Deactivate ${p.username}`}
                  onClick={() => {
                    setConfirmErr("");
                    setConfirm(p);
                  }}
                >
                  Deactivate
                </button>
              </>
            ) : (
              <button
                type="button"
                ref={reg(`reactivate:${p.id}`)}
                style={{ ...rowBtn, ...dimmed(busy === `reactivate:${p.id}`) }}
                className="coarse-tap"
                aria-label={`Reactivate ${p.username}`}
                onClick={() => void reactivate(p)}
              >
                {busy === `reactivate:${p.id}` ? "Reactivating…" : "Reactivate"}
              </button>
            )}
          </span>
        )}
        {rowErr[p.id] && (
          <div role="alert" style={{ ...errText, flexBasis: "100%" }}>
            {rowErr[p.id]}
          </div>
        )}
      </li>
    );
  }

  function renderInvite(i: Invite, order: Invite[], n: number) {
    const when = fmtWhen(i.created_at);
    return (
      <li
        key={i.id}
        data-testid="invite-row"
        style={{
          listStyle: "none",
          padding: "16px 0",
          borderTop: n === 0 ? "none" : `1px solid ${tokens.color.borderInner}`,
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 8,
        }}
      >
        <div style={{ ...small, flex: "1 1 200px", overflowWrap: "anywhere" }}>
          {`Created ${when} · Expires ${fmtWhen(i.expires_at)}`}
        </div>
        <button
          type="button"
          ref={reg(`revoke:${i.id}`)}
          style={{ ...rowBtn, ...dimmed(busy === `revoke:${i.id}`) }}
          className="coarse-tap"
          aria-label={`Revoke the invite created ${when}`}
          onClick={() => void revoke(i, order)}
        >
          Revoke
        </button>
        {rowErr[`i${i.id}`] && (
          <div role="alert" style={{ ...errText, flexBasis: "100%" }}>
            {rowErr[`i${i.id}`]}
          </div>
        )}
      </li>
    );
  }

  const sorted = people ? [...people].sort(byAdminThenName) : null;
  const pendingInvites = [...invites].sort((a, b) => b.created_at.localeCompare(a.created_at));

  return (
    <div id="people" style={card} data-testid="people-card">
      <h2 style={{ fontSize: "var(--fs-h3, 15px)", fontWeight: 600, margin: "0 0 4px" }}>People</h2>
      <div style={{ ...small, marginBottom: 16 }}>
        Everyone who can sign in to this monai. You see names and sign-in times, never anyone&apos;s money.
      </div>

      {panel ? (
        <LinkPanelView
          panel={panel}
          field={field}
          copyErr={copyErr}
          link={link(panel)}
          onCopy={() => void copy(panel)}
          onClose={closePanel}
        />
      ) : (
        <div style={{ margin: "8px 0" }}>
          <button
            type="button"
            ref={inviteBtn}
            style={{ ...primaryBtn, ...dimmed(creating) }}
            className="coarse-tap"
            aria-disabled={creating}
            onClick={() => void invite()}
          >
            {creating ? "Making the link…" : "Invite someone"}
          </button>
          {createErr && (
            <div role="alert" style={{ ...errText, marginTop: 8 }}>
              {createErr}
            </div>
          )}
        </div>
      )}

      <div aria-busy={people === null && listError === null}>
        {listError !== null ? (
          <div role="alert" style={{ ...errText, display: "flex", flexDirection: "column", gap: 8, alignItems: "flex-start" }}>
            <span>{`Couldn't load people: ${listError}.`}</span>
            <button type="button" style={rowBtn} className="coarse-tap" onClick={() => void loadAll()}>
              Try again
            </button>
          </div>
        ) : sorted === null ? (
          <Skeleton label="Loading people" style={{ display: "grid", gap: 10 }}>
            <Bone w="70%" h={14} />
            <Bone w="55%" h={14} />
            <Bone w="62%" h={14} />
          </Skeleton>
        ) : (
          <>
            <ul aria-label="People" style={{ margin: 0, padding: 0 }}>
              {sorted.map(renderRow)}
            </ul>
            {sorted.every((p) => p.is_admin) && (
              <div style={small}>Nobody else has joined yet. Choose Invite someone to send a link.</div>
            )}
            <h3 style={{ ...panelHeading, fontSize: "var(--fs-body, 14px)", marginTop: 16 }}>Pending invites</h3>
            {pendingInvites.length === 0 ? (
              <div style={small}>No pending invites. Choose Invite someone to make a link.</div>
            ) : (
              <ul aria-label="Pending invites" style={{ margin: 0, padding: 0 }}>
                {pendingInvites.map((i, n) => renderInvite(i, pendingInvites, n))}
              </ul>
            )}
          </>
        )}
      </div>

      {confirm && (
        <ConfirmDialog
          message={`Deactivate ${nameOf(confirm)}?`}
          confirmLabel={busy?.startsWith("deactivate") ? "Deactivating…" : "Deactivate"}
          cancelLabel="Keep active"
          confirmDisabled={busy !== null}
          onConfirm={() => void deactivate(confirm)}
          onCancel={() => setConfirm(null)}
        >
          <div style={{ ...body14, display: "flex", flexDirection: "column", gap: 8 }}>
            <span>{`${nameOf(confirm)} is signed out on every device and can't sign in until you reactivate them. Their accounts, records and shares stay exactly as they are. Any unused reset link for ${nameOf(confirm)} stops working.`}</span>
            {confirmErr && (
              <span role="alert" style={errText}>
                {confirmErr}
              </span>
            )}
          </div>
        </ConfirmDialog>
      )}

      <div role="status" aria-live="polite" data-testid="people-status" style={{ ...hint, minHeight: 18, marginTop: 8 }}>
        {status}
      </div>
    </div>
  );
}

/** The shown-once link: one read-only field, Copy link, and a close that drops the token. */
function LinkPanelView(props: {
  panel: LinkPanel;
  field: React.RefObject<HTMLInputElement>;
  copyErr: boolean;
  link: string;
  onCopy: () => void;
  onClose: () => void;
}) {
  const { panel, field, copyErr, link, onCopy, onClose } = props;
  const heading = panel.kind === "invite" ? "Invite link" : `Reset link for ${panel.name}`;
  const body =
    panel.kind === "invite"
      ? "Send this link to the person you're inviting. It works once and expires in 72 hours."
      : `Send this link to ${panel.name}. It works once and expires in 24 hours. Using it signs ${panel.name} out everywhere else and lets them choose a new password. Any earlier reset link for ${panel.name} no longer works.`;
  return (
    <div
      role="group"
      aria-labelledby="people-link-heading"
      style={{ ...warmBox, padding: 16, margin: "8px 0 16px", display: "flex", flexDirection: "column", gap: 16 }}
    >
      <h3 id="people-link-heading" style={panelHeading}>
        {heading}
      </h3>
      <div>{body}</div>
      <div style={{ ...hint, fontWeight: 600, color: tokens.color.ink }}>You won&apos;t see this link again after you close this.</div>
      <input
        ref={field}
        type="text"
        readOnly
        aria-label={heading}
        value={link}
        style={{
          width: "100%",
          boxSizing: "border-box",
          fontSize: 16,
          padding: "8px 12px",
          background: tokens.color.inputBg,
          border: `1px solid ${tokens.color.border2}`,
          borderRadius: tokens.radius.sm,
          color: tokens.color.ink,
        }}
      />
      {copyErr && (
        <div role="alert" style={{ ...errText, fontSize: "var(--fs-xs, 12px)" }}>
          Couldn&apos;t copy it automatically. The link is selected, so copy it with your keyboard.
        </div>
      )}
      {panel.copied && (
        <div role="status" style={{ ...hint, color: tokens.color.green }}>
          Link copied.
        </div>
      )}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button type="button" style={primaryBtn} className="coarse-tap" onClick={onCopy}>
          Copy link
        </button>
        <button type="button" style={rowBtn} className="coarse-tap" onClick={onClose}>
          {panel.copied ? "Done" : "Close without copying"}
        </button>
      </div>
    </div>
  );
}
