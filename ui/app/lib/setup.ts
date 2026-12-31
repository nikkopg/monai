// The setup walkthrough's state (Phase 52): read from /api/auth/me, saved with PUT /api/me/onboarding.
import { extractDetail } from "./api";

export type Setup = { step: 1 | 2 | 3 | null; skipped: number[]; deferred: boolean; done: boolean; username?: string };
type Patch = { step?: 1 | 2 | 3; skipped?: number[]; deferred?: boolean; done?: true };

// Null unless `body.setup` has the right shape: a missing state never redirects (D-07).
export function readSetup(body: unknown): Setup | null {
  const s = (body as { setup?: Setup } | null)?.setup;
  const ok =
    !!s && [null, 1, 2, 3].includes(s.step) && Array.isArray(s.skipped) &&
    typeof s.deferred === "boolean" && typeof s.done === "boolean";
  return ok ? s : null;
}

export async function loadSetup(): Promise<Setup | null> {
  try {
    const r = await fetch("/api/auth/me", { cache: "no-store" });
    if (!r.ok) return null;
    const body = await r.json();
    const setup = readSetup(body);
    return setup && { ...setup, username: body.username };
  } catch {
    return null;
  }
}

export async function saveSetup(patch: Patch): Promise<{ setup: Setup } | { error: string }> {
  let r: Response;
  try {
    r = await fetch("/api/me/onboarding", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  } catch {
    return { error: "monai can't be reached" };
  }
  // 502 and up is the proxy: the request never got through to monai.
  if (!r.ok) return { error: r.status >= 502 ? "monai can't be reached" : await extractDetail(r) };
  const setup = readSetup(await r.json().catch(() => null));
  if (!setup) return { error: "unexpected answer" };
  // Lets a mounted Nav update at once; saving only the step changes nothing it shows.
  if ("done" in patch || "deferred" in patch) window.dispatchEvent(new CustomEvent("monai:setup", { detail: setup }));
  return { setup };
}

/** Said on step 3, in the chat strip and when the chat can't answer: one promise, one wording. */
export const APPROVAL_TEXT =
  "You ask for a change in your own words, and monai shows a card with exactly what it will save. Approve saves it. Reject throws it away. If you do neither, nothing is saved.";

/** The account the example sentence names: your own liquid one, else any liquid one you can see. */
export function pickAccount<A extends { type: string; is_owner?: boolean }>(accounts: A[]): A | undefined {
  const liquid = accounts.filter((a) => a.type === "liquid");
  return liquid.find((a) => a.is_owner !== false) ?? liquid[0];
}

// Unfinished on purpose: no amount and no merchant, so nothing made up can be approved (D-20).
export function prefillFor(accountName: string | null): string {
  return accountName ? `Add an expense from ${accountName}: ` : "Add an expense: ";
}

/** A skip that wasn't stored: Overview would send the person straight back. */
export function skipFailedLine(detail: string): string {
  return `Couldn't save that: ${detail}. Overview will keep opening setup until it's saved.`;
}

/** The one way out of setup, from /welcome and the chat strip. Returns the words to show, or null. */
export async function finishSetup(): Promise<string | null> {
  const res = await saveSetup({ done: true });
  return "error" in res ? `Couldn't finish setup: ${res.error}. Try again.` : null;
}
