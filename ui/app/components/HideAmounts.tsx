"use client";

import { useState, useSyncExternalStore } from "react";
import { tokens } from "../styles";

// Hide amounts, for when someone can see the screen (261121-fwp). One setting
// for both hero cards (Overview net worth, Investments total value), mirrored
// onto <html> as data-hide-amounts. RollingNumber rolls the headline figures
// down to dots; the smaller amounts on the cards turn to dots. The choice is
// per user, saved on the server (Phase 51, D-17). Unknown counts as hidden:
// AppShell sets the attribute on mount, before any page's data arrives, and
// clears it only when /api/auth/me answers "shown", has no value, or fails, so
// real numbers never flash. KEY is the old per-browser value, read once.
const KEY = "monai.hideAmounts";
const EVENT = "monai:hide-amounts";

export const MASK = "••••••";

function isHidden() {
  return document.documentElement.dataset.hideAmounts === "1";
}

function apply(hidden: boolean) {
  if (hidden) document.documentElement.dataset.hideAmounts = "1";
  else delete document.documentElement.dataset.hideAmounts;
  window.dispatchEvent(new Event(EVENT));
}

// PUT the choice. null on success, else the reason (the server's detail or the status).
async function putPreference(hidden: boolean): Promise<string | null> {
  try {
    const r = await fetch("/api/me/preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hide_amounts: hidden }),
    });
    if (r.ok) return null;
    const body = await r.json().catch(() => null);
    return typeof body?.detail === "string" ? body.detail : `HTTP ${r.status}`;
  } catch (e) {
    return e instanceof Error ? e.message : "network error";
  }
}

// Apply at once, save, and put the old value back if the save fails.
export async function setHideAmounts(next: boolean): Promise<string | null> {
  const before = isHidden();
  apply(next);
  const err = await putPreference(next);
  if (err !== null) apply(before);
  return err;
}

// One copy per page load: React's dev double-mount (and a bare-to-app navigation) run init again.
let moveStarted = false;

export async function initHideAmounts() {
  apply(true);
  try {
    const r = await fetch("/api/auth/me", { cache: "no-store" });
    if (!r.ok) return apply(false);
    const saved = (await r.json().catch(() => null))?.preferences?.hide_amounts;
    if (typeof saved === "boolean") return apply(saved);
    // No saved choice yet: copy this browser's old one over, once.
    let old: string | null = null;
    try {
      old = localStorage.getItem(KEY);
    } catch {
      // ignore (e.g. storage disabled)
    }
    if (old !== "1" && old !== "0") return apply(false);
    apply(old === "1");
    if (moveStarted) return;
    moveStarted = true;
    if ((await putPreference(old === "1")) === null) {
      try {
        localStorage.removeItem(KEY);
      } catch {
        // ignore
      }
    }
  } catch {
    apply(false);
  }
}

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange);
  return () => window.removeEventListener(EVENT, onChange);
}

export function useHideAmounts(): [boolean, () => Promise<string | null>] {
  const hidden = useSyncExternalStore(subscribe, isHidden, () => false);
  return [hidden, () => setHideAmounts(!isHidden())];
}

// Eye (amounts shown) or eye with a slash (hidden), on the dark hero card.
export function HideAmountsButton() {
  const [hidden, toggle] = useHideAmounts();
  const [failed, setFailed] = useState(false);
  return (
    <button
      type="button"
      className="tap44"
      aria-pressed={hidden}
      aria-label={hidden ? "Show amounts" : "Hide amounts"}
      title={hidden ? "Show amounts" : "Hide amounts"}
      onClick={async () => setFailed((await toggle()) !== null)}
      style={{
        display: "inline-flex",
        alignItems: "center",
        background: "transparent",
        border: "none",
        padding: 2,
        color: tokens.color.inkTextMuted,
      }}
    >
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
        <circle cx="12" cy="12" r="3" />
        {hidden && <path d="M4 4l16 16" />}
      </svg>
      <span className="sr-only" role="status">
        {failed ? "Couldn't save the hide amounts setting." : ""}
      </span>
    </button>
  );
}
