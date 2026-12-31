import { fmtAmount } from "./money";

// Wording for shared accounts (Phase 49 UI-SPEC). Pure, so a browserless spec can pin it.

// Up to three names, then "and N others".
function names(list: string[]): string {
  if (list.length <= 3) return list.join(", ");
  const rest = list.length - 3;
  return `${list.slice(0, 3).join(", ")} and ${rest} ${rest === 1 ? "other" : "others"}`;
}

/** The muted line under an account name; null on a private account. */
export function sharedWithLine(a: { isOwner: boolean; owner: string; members: string[]; me: string }): string | null {
  if (a.isOwner) return a.members.length ? `Shared with ${names(a.members)}` : null;
  const others = a.members.filter((m) => m !== a.me);
  return others.length ? `Owned by ${a.owner}. Also shared with ${names(others)}` : `Owned by ${a.owner}`;
}

export function recordsLabel(n: number): string {
  return n === 0 ? "No records" : n === 1 ? "1 record" : `${n} records`;
}

const rp = (v: number) => `Rp ${fmtAmount(Math.abs(v), "IDR")}`;

/** The preview's Balance row: rupiah as is, USD with its rupiah value, or USD alone with no rate. */
export function previewBalanceLine(ccy: string, balance: number, idr: number | null): string {
  if (ccy !== "USD") return `Rp ${fmtAmount(balance, "IDR")}`;
  const usd = `USD ${fmtAmount(balance, "USD").replace(/ USD$/, "")}`;
  return idr === null
    ? `${usd}. No exchange rate is available, so the rupiah value can't be shown yet`
    : `${usd}, about Rp ${fmtAmount(idr, "IDR")}`;
}

const NO_RATE = "Can't be worked out until a USD rate is available";

/** What the account does to the chosen person's net worth; the verb follows the sign, the amount is unsigned. */
export function netWorthSentence(name: string, idr: number | null, action: "add" | "remove"): string {
  if (idr === null) return NO_RATE;
  if (idr === 0) return `Doesn't change ${name}'s net worth`;
  const gains = action === "add" ? idr > 0 : idr < 0;
  return gains ? `Adds ${rp(idr)} to ${name}'s net worth` : `Takes ${rp(idr)} off ${name}'s net worth`;
}

/** The Stop sharing net-worth row: the sentence plus what happens to the trend. */
export function removeNetWorthLine(account: string, name: string, idr: number | null): string {
  const trend = `${account} disappears from ${name}'s net-worth trend for every month.`;
  return idr === null ? `${NO_RATE}. ${trend}` : `${netWorthSentence(name, idr, "remove")}, and ${trend}`;
}

/** The Leave dialog body, built from the member's own rupiah balance (the preview route is owner-only). */
export function leaveBody(owner: string | undefined, idr: number | null): string {
  const trend = "disappears from your net-worth trend for every month";
  const money =
    idr === null
      ? `It leaves your net worth and ${trend}.`
      : idr === 0
        ? `It doesn't change your net worth, but it ${trend}.`
        : idr > 0
          ? `It takes ${rp(idr)} off your net worth and ${trend}.`
          : `It adds ${rp(idr)} to your net worth and ${trend}.`;
  return `You'll no longer see this account or its records. ${money} Records you added stay in the account. To come back, ask ${owner || "the owner"}.`;
}

export type SharedFlags = { is_owner?: boolean; member_usernames?: string[] };

/** An account other people can see: it has members, or the viewer is not its owner. */
export function isSharedAccount(a?: SharedFlags | null): boolean {
  return a != null && ((a.member_usernames?.length ?? 0) > 0 || a.is_owner === false);
}

/** The option text in a funding select. */
export function accountOption(a: { name: string } & SharedFlags): string {
  return isSharedAccount(a) ? `${a.name} (shared)` : a.name;
}

/** What others on a shared account will see of a trade paid from or into it. */
export function fundingHint(kind: "buy" | "sell" | "coupon"): string {
  const what = { buy: "an investment purchase", sell: "an investment sale", coupon: "an investment income entry" }[kind];
  return `Other people on this account will see ${what}, with no details.`;
}
