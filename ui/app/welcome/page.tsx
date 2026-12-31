"use client";

// The setup walkthrough (Phase 52), framed like /invite and without the sidebar. The step on
// screen is ?step=, else the saved one, else 1.
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Skeleton, { Bone } from "../components/Skeleton";
import HoldingOverrideModal from "../investments/HoldingOverrideModal";
import PlatformManager, { type Platform } from "../investments/PlatformManager";
import { sectionTitle } from "../investments/sectionStyles";
import { extractDetail } from "../lib/api";
import { fmtAmount } from "../lib/money";
import { APPROVAL_TEXT, finishSetup, loadSetup, pickAccount, saveSetup, skipFailedLine, type Setup } from "../lib/setup";
import { sharedWithLine } from "../lib/share";
import type { Account } from "../overview/AccountManager";
import { chipNeutral, chipWarm, hint } from "../settings/mcpShared";
import { btn, btnDark, btnGhost, card, input, label, tokens } from "../styles";

const t = tokens.color;

const STEPS = [
  ["Add your accounts", "Add the places you keep money: bank accounts, e-wallets, cash. You can add more later in Settings."],
  ["Add your investments", "Add each app or broker you invest with, then what you hold there today. If you don't invest, skip this step."],
  ["Try the chat", "Ask monai about your accounts, then ask it to add something you really spent."],
];

const textButton: React.CSSProperties = {
  border: 0, background: "none", padding: 0, minHeight: 44, cursor: "pointer",
  fontFamily: "inherit", fontSize: "var(--fs-body, 14px)", fontWeight: 600, color: t.muted3,
};

export default function WelcomePage() {
  return (
    <Suspense fallback={null}>
      <Welcome />
    </Suspense>
  );
}

function Welcome() {
  const router = useRouter();
  const param = Number(useSearchParams().get("step"));
  // undefined: /api/auth/me has not answered yet. null: it gave no setup state.
  const [setup, setSetup] = useState<Setup | null | undefined>(undefined);
  const [skipping, setSkipping] = useState(false);
  const [skipError, setSkipError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [finishError, setFinishError] = useState<string | null>(null);
  const [noAccount, setNoAccount] = useState(false);
  const [placeLost, setPlaceLost] = useState(false);
  // What the server holds as far as this page knows. `setup` keeps the loaded answer, so that
  // plain /welcome (browser Back to the entry) still means the step it first showed.
  const saved = useRef<Setup | null>(null);
  const shown = useRef<number>();
  const h1 = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    void loadSetup().then((s) => {
      saved.current = s;
      setSetup(s);
    });
  }, []);
  useEffect(() => {
    if (setup?.done) router.replace("/overview");
  }, [setup, router]);

  // Waits for the save: Overview would send an unsaved skip straight back here.
  async function skip() {
    setSkipping(true);
    setSkipError(null);
    const res = await saveSetup({ deferred: true });
    if ("setup" in res) return router.replace("/overview");
    setSkipError(res.error);
    setSkipping(false);
  }

  const loading = setup === undefined || setup?.done;
  const step = param === 1 || param === 2 || param === 3 ? param : (setup?.step ?? 1);
  const [title, stepLine] = STEPS[step - 1];
  const subline = step === 3 && noAccount ? "You haven't added an account yet, so there's nothing to ask about." : stepLine;

  // Never blocks moving on; a failure only warns that setup may reopen earlier.
  const put = useCallback(async (patch: Parameters<typeof saveSetup>[0]) => {
    const res = await saveSetup(patch);
    setPlaceLost("error" in res);
  }, []);

  useEffect(() => {
    if (loading) return;
    if (shown.current !== undefined && shown.current !== step) {
      window.scrollTo(0, 0);
      h1.current?.focus({ preventScroll: true });
    }
    shown.current = step;
    // A typed URL or browser Back: the footer's forward button has already saved its own move.
    if (saved.current && (saved.current.step ?? 1) !== step) {
      saved.current = { ...saved.current, step: step as 1 | 2 | 3 };
      void put({ step: step as 1 | 2 | 3 });
    }
  }, [loading, step, put]);

  // Only a list that loaded and holds no liquid account says so; a failed one reads as normal.
  useEffect(() => {
    setNoAccount(false);
    if (loading || step !== 3) return;
    void getJson("/api/accounts").then(
      (rows: Row[]) => setNoAccount(!pickAccount(rows)),
      () => {},
    );
  }, [loading, step]);

  // Overview reads cached prices only, so fetch the new holdings' prices while step 3 is read.
  useEffect(() => {
    if (!loading && step === 3) void fetch("/api/investments/summary").catch(() => {});
  }, [loading, step]);

  async function finish() {
    setFinishing(true);
    setFinishError(null);
    const error = await finishSetup();
    if (!error) return router.replace("/overview");
    setFinishError(error);
    setFinishing(false);
  }

  const frame: Frame = {
    step,
    busy: skipping || adding || finishing,
    placeLost,
    onBack: () => router.push(`/welcome?step=${step - 1}`),
    // Skip this step puts this step in `skipped`; Continue takes it out.
    onForward: (own) => {
      const to = (step + 1) as 2 | 3;
      const known = saved.current;
      const patch = {
        step: to,
        ...(known && { skipped: [...known.skipped.filter((n) => n !== step), ...(own ? [] : [step])].sort() }),
      };
      if (known) saved.current = { ...known, ...patch };
      router.push(`/welcome?step=${to}`);
      void put(patch);
    },
  };

  return (
    <div className="auth-page">
      <div
        className="auth-card"
        style={{ width: 680, background: t.panel, border: `1px solid ${t.border2}`, borderRadius: tokens.radius.xl, boxShadow: tokens.shadow.panel }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 32 }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
            <span style={{ fontFamily: tokens.font.serif, fontSize: 30, letterSpacing: "-0.5px", lineHeight: 1 }}>monai</span>
            <span style={{ width: 6, height: 6, borderRadius: "50%", background: t.green }} />
          </div>
          {!loading && (
            <button type="button" className="tap44" style={textButton} disabled={frame.busy} onClick={skip}>
              {skipping ? "Saving…" : "Skip setup for now"}
            </button>
          )}
        </div>
        {loading ? (
          <Skeleton label="Loading setup" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Bone w="60%" h={40} />
            <Bone w="100%" h={16} />
          </Skeleton>
        ) : (
          <>
            {skipError && (
              <div style={{ marginBottom: 16, fontSize: "var(--fs-xs, 12px)", lineHeight: 1.5, overflowWrap: "anywhere" }}>
                <p role="alert" style={{ margin: "0 0 4px", color: t.terracottaText }}>
                  {skipFailedLine(skipError)}
                </p>
                <Link href="/records" className="tap44" style={{ color: t.text }}>
                  Go to Records instead
                </Link>
              </div>
            )}
            <p style={{ fontSize: "var(--fs-xs, 12px)", color: t.muted3, lineHeight: 1.5, margin: "0 0 8px" }}>Step {step} of 3</p>
            <h1 ref={h1} tabIndex={-1} style={{ fontFamily: tokens.font.serif, fontWeight: 400, fontSize: "var(--fs-title, 40px)", lineHeight: 1.1, letterSpacing: "-0.5px", margin: "0 0 8px" }}>
              {title}
            </h1>
            <p style={{ fontSize: "var(--fs-body, 14px)", color: t.muted3, lineHeight: 1.5, margin: "0 0 24px" }}>{subline}</p>
            {step === 1 ? (
              <AccountsStep frame={frame} me={setup?.username ?? ""} adding={adding} onAdding={setAdding} />
            ) : step === 2 ? (
              <InvestmentsStep frame={frame} />
            ) : (
              <>
                <section style={{ ...card, marginBottom: 0 }}>
                  <p style={{ fontSize: "var(--fs-body, 14px)", lineHeight: 1.5, margin: "0 0 16px" }}>{APPROVAL_TEXT}</p>
                  <button
                    type="button"
                    disabled={frame.busy}
                    onClick={() => router.push(noAccount ? "/welcome?step=1" : "/chat?setup=1")}
                    style={{ ...(noAccount ? btnGhost : btnDark), minHeight: 44 }}
                  >
                    {noAccount ? "Add an account" : "Open the chat"}
                  </button>
                </section>
                <Footer
                  frame={frame}
                  end={
                    <button type="button" disabled={frame.busy} onClick={finish} style={{ ...(noAccount ? btnDark : btnGhost), minHeight: 44, marginLeft: "auto" }}>
                      {finishing ? "Finishing…" : "Finish"}
                    </button>
                  }
                />
                {finishError && <p role="alert" style={{ ...alertLine, marginTop: 8 }}>{finishError}</p>}
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

type Row = Omit<Account, "current_balance">;

const control: React.CSSProperties = { ...input, minHeight: 44 };
const alertLine: React.CSSProperties = { ...hint, color: t.terracottaText, margin: 0, overflowWrap: "anywhere" };
const inlineLink: React.CSSProperties = { color: t.text };
const CANT_REACH = "monai can't be reached";

// A read that fails throws the words to show.
async function getJson(url: string) {
  const r = await fetch(url, { cache: "no-store" }).catch(() => null);
  if (!r || r.status >= 502) throw new Error(CANT_REACH);
  if (!r.ok) throw new Error(await extractDetail(r));
  return r.json();
}

type Frame = { step: number; busy: boolean; placeLost: boolean; onBack: () => void; onForward: (own: boolean) => void };

// The row under a step's last card; its status line is the 24px gap above the buttons (A5).
// `own`: the person has added something of theirs on this step.
function Footer({ frame, status, own = false, onForward = frame.onForward, end }: {
  frame: Frame; status?: string; own?: boolean; onForward?: (own: boolean) => void; end?: React.ReactNode;
}) {
  return (
    <>
      <p role="status" style={{ ...hint, display: "flex", alignItems: "center", minHeight: 24, margin: 0 }}>
        {status || (frame.placeLost && "Couldn't save your place. If you leave now, setup may reopen at an earlier step.")}
      </p>
      <div data-testid="setup-footer" style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
        {frame.step > 1 && (
          <button type="button" disabled={frame.busy} onClick={frame.onBack} style={{ ...btnGhost, minHeight: 44 }}>Back</button>
        )}
        {frame.step < 3 && (
          <button type="button" disabled={frame.busy} onClick={() => onForward(own)} style={{ ...(own ? btnDark : btnGhost), minHeight: 44, marginLeft: "auto" }}>
            {own ? "Continue" : "Skip this step"}
          </button>
        )}
        {end}
      </div>
    </>
  );
}

// Step 1 (D-10, D-11): what's there, then one account at a time, saved as it's added.
function AccountsStep({ frame, me, adding, onAdding }: {
  frame: Frame; me: string; adding: boolean; onAdding: (on: boolean) => void;
}) {
  const [accounts, setAccounts] = useState<Row[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [balances, setBalances] = useState<Record<number, number> | null>({}); // null: they didn't load
  const [name, setName] = useState("");
  const [currency, setCurrency] = useState("IDR");
  const [balance, setBalance] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [blocked, setBlocked] = useState(false);
  const addRef = useRef<HTMLButtonElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const balanceRef = useRef<HTMLInputElement>(null);
  const seq = useRef(0);

  // Two requests, so rows show before their balances. An older answer is dropped.
  const reload = useCallback(() => {
    const n = ++seq.current;
    setListError(null);
    void getJson("/api/accounts").then(
      (rows: Row[]) => n === seq.current && setAccounts(rows),
      (e: Error) => n === seq.current && setListError(e.message),
    );
    void getJson("/api/net-worth").then(
      (body: { liquid_accounts: { id: number; native_balance: number }[] }) =>
        n === seq.current && setBalances(Object.fromEntries(body.liquid_accounts.map((a) => [a.id, a.native_balance]))),
      () => n === seq.current && setBalances(null),
    );
  }, []);
  useEffect(reload, [reload]);

  // Shared with me first, then my own; the API's name order holds inside each group.
  const rows = (accounts ?? [])
    .filter((a) => a.type === "liquid")
    .sort((a, b) => Number(a.is_owner !== false) - Number(b.is_owner !== false));
  const anyShared = rows.some((a) => a.is_owner === false);
  const anyOwn = rows.some((a) => a.is_owner !== false);

  // Only a number the field would accept is echoed, so the line never shows a rounded one.
  const typed = Number(balance);
  const echo =
    balance !== "" && (currency === "USD" ? Math.abs(typed * 100 - Math.round(typed * 100)) < 1e-6 : Number.isInteger(typed))
      ? `Saves as ${currency === "USD" ? "" : "Rp "}${fmtAmount(typed, currency)}`
      : null;

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setStatus("");
    setError(null);
    setBlocked(false);
    const added = name.trim();
    if (!added) return setError("Enter a name for the account.");
    onAdding(true);
    const r = await fetch("/api/accounts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: added, type: "liquid", currency, ...(balance !== "" && { opening_balance: typed }) }),
    }).catch(() => null);
    if (r?.ok) {
      setName("");
      setCurrency("IDR");
      setBalance("");
      if (balanceRef.current) balanceRef.current.value = "";
      nameRef.current?.focus();
      setStatus(`${added} was added.`);
    } else {
      // 502 and up is the proxy, not a refusal, so it can't claim that nothing changed.
      setError(
        !r || r.status >= 502
          ? `${CANT_REACH}. Check your connection, then try again. The same account can't be added twice.`
          : `Couldn't add the account: ${await extractDetail(r)}. Nothing was changed.`,
      );
    }
    onAdding(false);
    reload(); // also after a failure: a lost reply may have saved it
  }

  // Moving on would drop a half-typed account without a word.
  function forward(own: boolean) {
    if (name || balance || balanceRef.current?.validity.badInput) {
      setBlocked(true);
      addRef.current?.focus();
      return;
    }
    frame.onForward(own);
  }

  return (
    <>
      <section style={card}>
        <h2 style={{ ...sectionTitle, marginBottom: 8 }}>Accounts</h2>
        {anyShared && <p style={{ ...hint, margin: "0 0 8px" }}>Accounts shared with you are already here. You don&apos;t need to add them again.</p>}
        {listError && (
          <div>
            <p role="alert" style={alertLine}>Couldn&apos;t load your accounts: {listError}.</p>
            <button type="button" className="tap44" style={{ ...textButton, color: t.text }} onClick={reload}>Try again</button>
          </div>
        )}
        {!accounts && !listError && (
          <Skeleton label="Loading accounts" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            <Bone w="100%" h={20} />
            <Bone w="70%" h={20} />
          </Skeleton>
        )}
        {accounts && rows.length === 0 && <p style={{ ...hint, margin: 0 }}>No accounts yet. Add your first one below.</p>}
        <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {rows.map((a) => {
            const line = sharedWithLine({
              isOwner: a.is_owner !== false,
              owner: a.owner_username ?? "",
              members: (a.member_usernames ?? []).map((n) => (a.inactive_member_usernames?.includes(n) ? `${n} (inactive)` : n)),
              me,
            });
            return (
              <li key={a.id} style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "baseline", padding: "16px 0", borderTop: `1px solid ${t.borderInner}` }}>
                <div style={{ flex: "1 1 160px", minWidth: 0, overflowWrap: "anywhere" }}>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
                    <span style={{ fontWeight: 600, minWidth: 0 }}>{a.name}</span>
                    <span style={chipNeutral}>{a.currency ?? "IDR"}</span>
                    {a.is_owner === false && <span style={chipWarm}>Shared with you</span>}
                  </div>
                  {line && <div style={{ ...hint, marginTop: 4 }}>{line}</div>}
                </div>
                <span style={{ marginLeft: "auto", fontVariantNumeric: "tabular-nums" }}>
                  {balances === null ? (
                    <span title="Balance not available right now">–</span>
                  ) : (
                    balances[a.id] !== undefined && fmtAmount(balances[a.id], a.currency)
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      </section>

      <section style={{ ...card, marginBottom: 0 }}>
        <h2 style={{ ...sectionTitle, marginBottom: 16 }}>Add an account</h2>
        <form onSubmit={add} onInput={() => setBlocked(false)} style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div>
            <label htmlFor="acc-name" style={label}>Name</label>
            <input
              id="acc-name" ref={nameRef} value={name} onChange={(e) => setName(e.target.value)}
              required maxLength={255} autoComplete="off" style={control}
              aria-describedby={error ? "acc-error" : undefined}
            />
          </div>
          <div className="form-grid" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16, alignItems: "start" }}>
            <div>
              <label htmlFor="acc-currency" style={label}>Currency</label>
              <select id="acc-currency" value={currency} onChange={(e) => setCurrency(e.target.value)} style={control}>
                <option>IDR</option>
                <option>USD</option>
              </select>
            </div>
            <div>
              <label htmlFor="acc-balance" style={label}>Balance today ({currency})</label>
              {/* Uncontrolled on purpose: React mirrors a controlled value into the attribute, which
                  becomes the step base, and step="1" would then accept 1.5 rupiah. */}
              <input
                id="acc-balance" ref={balanceRef} type="number" step={currency === "USD" ? "0.01" : "1"}
                onChange={(e) => setBalance(e.target.value)} style={control}
                aria-describedby={echo ? "acc-help acc-echo" : "acc-help"}
              />
              <p id="acc-help" style={{ ...hint, margin: "4px 0 0" }}>
                Leave it empty to start at zero. Use a minus sign for money you owe, such as a credit card.
              </p>
              {echo && <p id="acc-echo" style={{ ...hint, margin: "4px 0 0", color: t.text }}>{echo}</p>}
            </div>
          </div>
          {error && <p id="acc-error" role="alert" style={alertLine}>{error}</p>}
          {blocked && (
            <p role="alert" style={alertLine}>This account isn&apos;t added yet. Choose Add account, or clear the name and balance to go on.</p>
          )}
          <button type="submit" ref={addRef} disabled={adding} style={{ ...btn, minHeight: 44, alignSelf: "flex-start" }}>
            {adding ? "Adding…" : "Add account"}
          </button>
          {anyOwn && (
            <p style={{ ...hint, margin: 0 }}>
              Something wrong? Rename an account or adjust its balance from its menu in{" "}
              <Link href="/settings#accounts" style={inlineLink}>Settings</Link>. To change its currency or remove it, delete its
              Adjustment in <Link href="/records" style={inlineLink}>Records</Link> first, then delete the account in Settings. Then
              choose Finish setup in the menu to come back.
            </p>
          )}
        </form>
      </section>
      <Footer frame={frame} status={status} own={anyOwn} onForward={forward} />
    </>
  );
}

type Held = {
  id: number; ticker: string; currency: string; asset_type: string | null;
  quantity: number | string; avg_cost: number | string; // money may arrive as strings
};
type HeldGroup = { platform_id: number; platform_name: string; holdings: Held[] };

const units = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 });

function heldLine(h: Held) {
  const quantity = Number(h.quantity);
  if (h.asset_type === "bond") return `Nominal ${fmtAmount(quantity, "IDR")} IDR`;
  return `${units.format(quantity)} ${quantity === 1 ? "unit" : "units"} · average cost ${fmtAmount(Number(h.avg_cost), "IDR")} IDR${
    h.currency === "USD" ? ", converted from dollars" : ""
  }`;
}

// Step 2 (D-14, D-17): platforms, then what is held there. /net-worth reads cached prices only, so
// nothing here waits for a market price.
function InvestmentsStep({ frame }: { frame: Frame }) {
  const [platforms, setPlatforms] = useState<Platform[] | null>(null);
  const [groups, setGroups] = useState<HeldGroup[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [holding, setHolding] = useState(false); // the Add holding dialog is open
  const [status, setStatus] = useState("");
  const [blocked, setBlocked] = useState(false);
  const platformsRef = useRef<HTMLDivElement>(null);
  const seq = useRef(0);

  // Two requests, so neither card waits for the other. An older answer is dropped.
  const reload = useCallback(() => {
    const n = ++seq.current;
    setListError(null);
    const fail = (e: Error) => n === seq.current && setListError(e.message);
    void getJson("/api/platforms").then((rows: Platform[]) => n === seq.current && setPlatforms(rows), fail);
    void getJson("/api/net-worth").then(
      (body: { investment_groups: HeldGroup[] }) => n === seq.current && setGroups(body.investment_groups),
      fail,
    );
  }, []);
  useEffect(reload, [reload]);

  const listed = (groups ?? [])
    .map((g) => ({ ...g, holdings: g.holdings.filter((h) => Number(h.quantity) !== 0) }))
    .filter((g) => g.holdings.length > 0);
  const dollar = listed.some((g) => g.holdings.some((h) => h.currency === "USD"));
  const own = !!platforms?.length;

  // The add form is PlatformManager's own: anything typed there and not added would be dropped.
  function forward(mine: boolean) {
    const form = platformsRef.current?.querySelector("form");
    if (form && Array.from(form.querySelectorAll("input")).some((i) => i.value)) {
      setBlocked(true);
      form.querySelector<HTMLButtonElement>('[type="submit"]')?.focus();
      return;
    }
    frame.onForward(mine);
  }

  return (
    <>
      <div ref={platformsRef} onInput={() => setBlocked(false)} onClick={() => setBlocked(false)}>
        <PlatformManager platforms={platforms ?? []} loaded={platforms !== null} onChanged={reload} />
      </div>
      {blocked && (
        <p role="alert" style={{ ...alertLine, margin: "0 0 var(--stack, 18px)" }}>
          This platform isn&apos;t added yet. Choose Add platform, or clear its fields to go on.
        </p>
      )}
      <section style={{ ...card, marginBottom: 0 }}>
        <h2 style={{ ...sectionTitle, marginBottom: 8 }}>Holdings</h2>
        <p style={{ ...hint, margin: "0 0 8px" }}>What you own today. Adding it here doesn&apos;t take money out of any account.</p>
        {listError && (
          <div>
            <p role="alert" style={alertLine}>Couldn&apos;t load your holdings: {listError}.</p>
            <button type="button" className="tap44" style={{ ...textButton, color: t.text }} onClick={reload}>Try again</button>
          </div>
        )}
        {platforms?.length === 0 ? (
          <p style={{ ...hint, margin: 0 }}>Add a platform first, then add what you hold there.</p>
        ) : !platforms || !groups ? (
          !listError && (
            <Skeleton label="Loading holdings" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <Bone w="100%" h={20} />
              <Bone w="70%" h={20} />
            </Skeleton>
          )
        ) : (
          listed.length === 0 && (
            <p style={{ ...hint, margin: "0 0 16px" }}>
              No holdings yet. Add each one with how much you have and what you paid for it on average.
            </p>
          )
        )}
        {listed.map((g) => (
          <div key={g.platform_id} style={{ borderTop: `1px solid ${t.borderInner}`, padding: "16px 0", overflowWrap: "anywhere" }}>
            <Link href={`/investments/${g.platform_id}`} className="tap44" style={{ ...inlineLink, fontWeight: 600 }}>
              {g.platform_name}
            </Link>
            <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
              {g.holdings.map((h) => (
                <li key={h.id} style={{ marginTop: 8 }}>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
                    <span style={{ fontWeight: 600, minWidth: 0 }}>{h.ticker}</span>
                    <span style={chipNeutral}>{h.currency}</span>
                  </div>
                  <div style={{ ...hint, marginTop: 4 }}>{heldLine(h)}</div>
                </li>
              ))}
            </ul>
          </div>
        ))}
        {own && (
          <button type="button" onClick={() => { setStatus(""); setHolding(true); }} style={{ ...btn, minHeight: 44 }}>
            Add holding
          </button>
        )}
        {listed.length > 0 && (
          <div style={{ ...hint, marginTop: 16 }}>
            <p style={{ margin: 0 }}>
              Something wrong with a holding? Edit or delete it from its menu on{" "}
              <Link href="/investments" style={inlineLink}>Investments</Link>.
            </p>
            {dollar && (
              <p style={{ margin: "4px 0 0" }}>
                A dollar holding is fixed on its platform&apos;s page: choose the platform name above, then Buy &amp; Sell,
                then edit or delete the buy dated the day you added it.
              </p>
            )}
            <p style={{ margin: "4px 0 0" }}>Then choose Finish setup in the menu to come back.</p>
          </div>
        )}
      </section>
      <Footer frame={frame} status={status} own={own} onForward={forward} />
      {holding && platforms && (
        <HoldingOverrideModal
          editingHolding={null}
          platforms={platforms}
          heading="Add holding"
          intro="Enter what you hold today. Your account balances stay the same."
          onClose={() => setHolding(false)}
          onSaved={() => {
            setStatus("Holding added.");
            reload();
          }}
        />
      )}
    </>
  );
}
