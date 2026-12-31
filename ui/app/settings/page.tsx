"use client";

import { useEffect, useRef, useState } from "react";

import { PASSWORD_ERRORS, passwordProblem } from "../lib/password";
import { tokens, card, input, btn, btnGhost, notice } from "../styles";
import CategoryManager from "./CategoryManager";
import SkillsCard from "./SkillsCard";
import OllamaModelField from "./OllamaModelField";
import ExternalMcpCard from "./ExternalMcpCard";
import PeopleCard from "./PeopleCard";
import ActivityCard from "./ActivityCard";
import AccountManager, { type Account, type Person } from "../overview/AccountManager";
import CsvUpload from "../overview/CsvUpload";
import PlatformManager, { type Platform } from "../investments/PlatformManager";
import { setHideAmounts, useHideAmounts } from "../components/HideAmounts";

// ---------------------------------------------------------------------------
// Settings page — v1.1 "paper" redesign. Same three independently-saveable
// cards (Model, Preferences; API Keys and the provider switch went with
// Claude/OpenAI in 261122-rmp), same GET/PUT
// /api/settings wiring (the catch-all proxy injects MONAI_API_KEY server-side).
// The live-refresh toggle from
// the mockup is intentionally omitted — there is no backend field for it and
// this milestone is presentation-only (a non-persisting toggle would be fake).
// ---------------------------------------------------------------------------

// llm_model and price_data_source are null for a non-admin (D-18).
type SettingsOut = {
  llm_model: string | null;
  base_currency: string;
  price_data_source: string | null;
};

type SaveState = {
  status: "idle" | "saving" | "success" | "error";
  message?: string;
};

// h2: each card is a section of the page (F008); margin reset from the h2 default.
const cardTitle: React.CSSProperties = {
  fontSize: "var(--fs-h3, 15px)",
  fontWeight: 600,
  margin: "0 0 4px",
};
const cardSub: React.CSSProperties = {
  fontSize: "var(--fs-body, 13px)",
  color: tokens.color.muted,
  marginBottom: 16,
};
const fieldLabel: React.CSSProperties = {
  fontSize: "var(--fs-xs, 12px)",
  color: tokens.color.muted2,
  marginBottom: 7,
  display: "block",
};

export default function SettingsPage() {
  const [loadError, setLoadError] = useState(false);

  const [model, setModel] = useState("");
  const [modelState, setModelState] = useState<SaveState>({
    status: "idle",
  });



  const [baseCurrency, setBaseCurrency] = useState("IDR");
  const [priceDataSource, setPriceDataSource] = useState("coingecko");
  const [preferencesState, setPreferencesState] = useState<SaveState>({
    status: "idle",
  });
  // Hide amounts is saved at once on change, to the account (D-17), not with Save Preferences.
  const [hideAmounts] = useHideAmounts();
  const [hideState, setHideState] = useState<SaveState>({ status: "idle" });

  // Accounts manager (moved here from the Overview page). AccountManager needs
  // each account's current_balance, which only GET /cashflow/summary returns
  // (the plain /accounts endpoint omits it); period is irrelevant to balances.
  const [accounts, setAccounts] = useState<Account[]>([]);
  // Sharing (Phase 49): the other people on this monai, and who is signed in.
  const [people, setPeople] = useState<Person[]>([]);
  const [me, setMe] = useState("");
  // null until /api/auth/me answers; false on any failure. Hiding admin parts is cosmetic: the backend 403s (D-17).
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null);
  // Bumped when the People card changes something, so the Activity card refetches.
  const [peopleChanges, setPeopleChanges] = useState(0);

  async function loadAccounts() {
    try {
      const [summary, shared] = await Promise.all([
        fetch("/api/cashflow/summary?period=this_month"),
        // who owns each account and who it is shared with (D-15); not in the balance rows
        fetch("/api/accounts").catch(() => null),
      ]);
      if (!summary.ok) return;
      const rows: Account[] = (await summary.json()).accounts ?? [];
      const extra = new Map<number, Account>();
      if (shared?.ok) {
        const list = await shared.json().catch(() => []);
        if (Array.isArray(list)) for (const a of list) extra.set(a.id, a);
      }
      setAccounts(
        rows.map((a) => {
          const x = extra.get(a.id);
          return x ? { ...a, is_owner: x.is_owner, owner_username: x.owner_username, member_usernames: x.member_usernames, inactive_member_usernames: x.inactive_member_usernames } : a;
        })
      );
    } catch {
      // non-fatal — the Accounts card just renders empty if this fails
    }
  }

  // Once on mount; a failure counts as nobody to share with (D-10).
  async function loadPeople() {
    const [dir, who] = await Promise.all([
      fetch("/api/users/directory").catch(() => null),
      fetch("/api/auth/me", { cache: "no-store" }).catch(() => null),
    ]);
    const list = dir?.ok ? await dir.json().catch(() => []) : [];
    setPeople(Array.isArray(list) ? list : []);
    const meBody = who?.ok ? await who.json().catch(() => null) : null;
    if (meBody) setMe(meBody.username ?? "");
    setIsAdmin(meBody?.is_admin === true);
  }

  // Platforms manager (moved here from the Investments page).
  const [platforms, setPlatforms] = useState<Platform[]>([]);

  async function loadPlatforms() {
    try {
      const r = await fetch("/api/platforms");
      if (r.ok) setPlatforms(await r.json());
    } catch {
      // non-fatal — the Platforms card just renders empty if this fails
    }
  }

  async function loadSettings() {
    try {
      const r = await fetch("/api/settings");
      if (!r.ok) {
        setLoadError(true);
        return;
      }
      const data: SettingsOut = await r.json();
      if (typeof data.llm_model === "string") setModel(data.llm_model);
      setBaseCurrency(data.base_currency);
      if (typeof data.price_data_source === "string") setPriceDataSource(data.price_data_source);
    } catch {
      setLoadError(true);
    }
  }

  useEffect(() => {
    loadAccounts();
    loadPlatforms();
    loadSettings();
    loadPeople();
  }, []);

  // Cards above a hash target load at different times (waiting for /api/auth/me, D-18, made some
  // later), so follow the page's height until the person acts, or for 10 s at most.
  const rootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const events = ["wheel", "touchstart", "pointerdown", "keydown", "focusin"];
    const observer = new ResizeObserver(() => {
      const id = window.location.hash.slice(1);
      if (id) document.getElementById(id)?.scrollIntoView();
    });
    const stop = () => {
      observer.disconnect();
      clearTimeout(timer);
      events.forEach((e) => window.removeEventListener(e, stop));
    };
    const timer = setTimeout(stop, 10_000);
    events.forEach((e) => window.addEventListener(e, stop, { passive: true, once: true }));
    if (rootRef.current) observer.observe(rootRef.current);
    return stop;
  }, []);

  async function putSettings(
    body: Record<string, string>,
    setState: (s: SaveState) => void
  ): Promise<boolean> {
    setState({ status: "saving" });
    try {
      const r = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!r.ok) {
        let detail = `HTTP ${r.status}`;
        try {
          const errBody = await r.json();
          detail = errBody?.detail ?? detail;
        } catch {
          // keep the status-based detail
        }
        setState({ status: "error", message: detail });
        return false;
      }
      setState({ status: "success" });
      return true;
    } catch (e) {
      setState({
        status: "error",
        message: e instanceof Error ? e.message : "network error",
      });
      return false;
    }
  }

  async function saveModel(e: React.FormEvent) {
    e.preventDefault();
    setModelState({ status: "idle" });
    await putSettings({ llm_model: model }, setModelState);
  }

  async function savePreferences(e: React.FormEvent) {
    e.preventDefault();
    setPreferencesState({ status: "idle" });
    await putSettings(
      { base_currency: baseCurrency, price_data_source: priceDataSource },
      setPreferencesState
    );
  }

  async function changeHideAmounts(next: boolean) {
    setHideState({ status: "saving" });
    const err = await setHideAmounts(next);
    setHideState(err === null ? { status: "success" } : { status: "error", message: err });
  }

  function statusMessage(state: SaveState) {
    if (state.status === "success") {
      return (
        <span style={{ color: tokens.color.green, fontSize: "var(--fs-xs, 12px)" }}>Saved.</span>
      );
    }
    if (state.status === "error") {
      return (
        <span style={{ color: tokens.color.terracotta, fontSize: "var(--fs-xs, 12px)" }}>
          Save failed: {state.message}. Your previous settings are unchanged. Try
          again.
        </span>
      );
    }
    return null;
  }

  const saveBtn = (state: SaveState): React.CSSProperties =>
    state.status === "saving" ? { ...btn, opacity: 0.6, cursor: "not-allowed" } : btn;

  return (
    <div ref={rootRef} className="tab-in" style={{ maxWidth: 720, margin: "0 auto", padding: "40px 44px 60px" }}>
      <div style={{ marginBottom: 28 }}>
        <h1
          style={{
            fontFamily: tokens.font.serif,
            fontWeight: 400,
            fontSize: "var(--fs-title, 40px)",
            margin: 0,
            letterSpacing: "-.5px",
          }}
        >
          Settings
        </h1>
      </div>

      {loadError && (
        <div style={{ ...card, color: tokens.color.terracotta }}>
          Couldn&apos;t load settings. Check the backend is running and reload
          the page.
        </div>
      )}

      {/* Nothing below the title until /api/auth/me answers: no admin control flashes for a non-admin (D-18) */}
      {isAdmin !== null && (
        <>
          {/* Card 1: Model (Ollama is the only provider since 261122-rmp), admin only (D-18) */}
          {isAdmin === true && (
          <div style={card}>
            <h2 style={cardTitle}>Model</h2>
            <div style={cardSub}>The Ollama model that answers your questions.</div>
            <form onSubmit={saveModel}>
              <label htmlFor="set-model" style={fieldLabel}>Model</label>
              <OllamaModelField value={model} onChange={setModel} />
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  marginTop: 18,
                }}
              >
                <button
                  className="tap44"
                  style={saveBtn(modelState)}
                  type="submit"
                  disabled={modelState.status === "saving"}
                >
                  {modelState.status === "saving" ? "Saving…" : "Save Model"}
                </button>
                {statusMessage(modelState)}
              </div>
            </form>
          </div>
          )}

          {/* Card 3: Categories — expandable tree manager (D-16) */}
          <div style={card}>
            <h2 style={cardTitle}>Categories</h2>
            <div style={cardSub}>
              {isAdmin === true
                ? "Manage the category hierarchy used across cashflow and chat."
                : "Add the categories you need. The admin renames, merges and deletes them."}
            </div>
            <CategoryManager onChanged={() => {}} isAdmin={isAdmin === true} />
          </div>

          {/* Card: Accounts — balances, rename/delete, adjust balance (moved from
              the Overview page). AccountManager renders its own card section. */}
          <AccountManager accounts={accounts} people={people} me={me} onChanged={loadAccounts} />

          {/* Card: Import CSV (moved from the Overview page); an import changes
              balances, so the accounts above reload. */}
          <CsvUpload onImported={loadAccounts} />

          {/* Card: Platforms (moved from the Investments page); add/edit/delete
              reload the list. PlatformManager renders its own card section. */}
          <PlatformManager platforms={platforms} onChanged={loadPlatforms} />

          {/* Card: Skills (Phase 40), admin only (D-26) */}
          {isAdmin === true && <SkillsCard />}

          {/* Card: External MCP servers (Phase 41), admin only (D-17) */}
          {isAdmin === true && <ExternalMcpCard />}

          {/* Card: People (Phase 51), admin only; id="people" so /settings#people scrolls here */}
          {isAdmin === true && <PeopleCard onChanged={() => setPeopleChanges((n) => n + 1)} />}

          {/* Card: Activity (Phase 51), admin only; refetches when People changes something */}
          {isAdmin === true && <ActivityCard refreshKey={peopleChanges} />}

          {/* Card: Password (Phase 46) */}
          <PasswordCard />

          {/* SET-03: the honest limit of who can read what, for everyone; static, no role */}
          <div style={{ ...notice, marginBottom: "var(--stack, 18px)" }}>
            {SET03_NOTICE}
          </div>

          {/* Card 4: Preferences */}
          <div style={{ ...card, marginBottom: 0 }}>
            <h2 style={cardTitle}>Preferences</h2>
            <div style={{ marginTop: 8, paddingBottom: isAdmin === true ? 16 : 0, marginBottom: isAdmin === true ? 16 : 0, borderBottom: isAdmin === true ? `1px solid ${tokens.color.borderInner}` : "none" }}>
              <label style={{ display: "flex", alignItems: "center", gap: 10, minHeight: 44, fontSize: "var(--fs-body, 13px)", cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={hideAmounts}
                  aria-describedby="set-hide-amounts-help"
                  onChange={(e) => changeHideAmounts(e.target.checked)}
                  style={{ width: 16, height: 16, margin: 0, accentColor: tokens.color.green }}
                />
                Hide amounts on screen
              </label>
              <div id="set-hide-amounts-help" style={{ ...cardSub, fontSize: "var(--fs-xs, 12px)", marginBottom: 0 }}>
                Shows dots instead of the amounts on the Overview and Investments cards. Saved to your account, so it applies on every device you sign in on.
              </div>
              {statusMessage(hideState)}
            </div>
            {/* Base currency and price source are server-wide: admin only (D-18). */}
            {isAdmin === true && (
              <form onSubmit={savePreferences}>
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 240px), 1fr))",
                    gap: 16,
                    marginTop: 8,
                    marginBottom: 18,
                  }}
                >
                  <div>
                    <label htmlFor="set-base-currency" style={fieldLabel}>Base currency</label>
                    <input
                      id="set-base-currency"
                      style={input}
                      type="text"
                      value={baseCurrency}
                      onChange={(e) => setBaseCurrency(e.target.value)}
                    />
                  </div>
                  <div>
                    <label htmlFor="set-price-source" style={fieldLabel}>Price data source</label>
                    <select
                      id="set-price-source"
                      style={input}
                      value={priceDataSource}
                      onChange={(e) => setPriceDataSource(e.target.value)}
                    >
                      <option value="coingecko">coingecko</option>
                      <option value="yfinance">yfinance</option>
                      <option value="manual">manual</option>
                    </select>
                  </div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <button
                    className="tap44"
                    style={saveBtn(preferencesState)}
                    type="submit"
                    disabled={preferencesState.status === "saving"}
                  >
                    {preferencesState.status === "saving"
                      ? "Saving…"
                      : "Save Preferences"}
                  </button>
                  {statusMessage(preferencesState)}
                </div>
              </form>
            )}
          </div>
        </>
      )}
    </div>
  );
}

const SET03_NOTICE =
  "The admin has access to this server and its database, so the admin can technically read everything stored here. monai gives the admin no screen for reading anyone else's records.";

const WRONG_CURRENT = "That isn't your current password.";
const PW_FAILED = "Couldn't change the password. Your current password still works. Try again.";
const pwInput: React.CSSProperties = { ...input, fontSize: 16, minHeight: 44 };
const pwErr: React.CSSProperties = { fontSize: "var(--fs-xs, 12px)", lineHeight: 1.45, color: tokens.color.terracottaText, marginTop: 4 };
type PwField = "current" | "new" | "confirm";

// Change your own password (AUTH-06). The backend answers a wrong current password
// with 422, never 401, so the AppShell session guard does not sign the person out.
function PasswordCard() {
  const [name, setName] = useState<string | null>(null);
  const [values, setValues] = useState<Record<PwField, string>>({ current: "", new: "", confirm: "" });
  const [status, setStatus] = useState<"idle" | "saving" | "done">("idle");
  const [err, setErr] = useState<{ field: PwField | "form"; msg: string } | null>(null);
  const [open, setOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const refs = { current: useRef<HTMLInputElement>(null), new: useRef<HTMLInputElement>(null), confirm: useRef<HTMLInputElement>(null) };

  useEffect(() => {
    if (open) refs.current.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  function close() {
    setOpen(false);
    setValues({ current: "", new: "", confirm: "" });
    setErr(null);
    setStatus("idle");
    requestAnimationFrame(() => toggleRef.current?.focus());
  }

  useEffect(() => {
    fetch("/api/auth/me", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((me) => me && setName(me.display_name ?? me.username))
      .catch(() => {});
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (status === "saving") return;
    const p = passwordProblem(values.new, values.confirm);
    if (p) {
      const field = p === "mismatch" ? "confirm" : "new";
      setStatus("idle");
      setErr({ field, msg: PASSWORD_ERRORS[p] });
      refs[field].current?.focus();
      return;
    }
    setErr(null);
    setStatus("saving");
    try {
      const r = await fetch("/api/auth/password", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password: values.current, new_password: values.new }),
      });
      if (r.ok) {
        setValues({ current: "", new: "", confirm: "" });
        setStatus("done");
        return;
      }
      const detail = r.status === 422 ? (await r.json().catch(() => null))?.detail : null;
      setStatus("idle");
      if (detail === WRONG_CURRENT) {
        setErr({ field: "current", msg: WRONG_CURRENT });
        setValues((v) => ({ ...v, current: "" }));
      } else if (detail === PASSWORD_ERRORS.short || detail === PASSWORD_ERRORS.long) {
        setErr({ field: "new", msg: detail });
      } else {
        setErr({ field: "form", msg: PW_FAILED });
      }
    } catch {
      setStatus("idle");
      setErr({ field: "form", msg: PW_FAILED });
    }
  }

  const field = (key: PwField, id: string, text: string, autoComplete: string, help?: string) => {
    const bad = err?.field === key;
    const describedBy = [help && `${id}-help`, bad && `${id}-err`].filter(Boolean).join(" ") || undefined;
    return (
      <div>
        <label htmlFor={id} style={fieldLabel}>{text}</label>
        <input
          id={id}
          ref={refs[key]}
          type="password"
          autoComplete={autoComplete}
          value={values[key]}
          onChange={(e) => setValues((v) => ({ ...v, [key]: e.target.value }))}
          aria-invalid={bad || undefined}
          aria-describedby={describedBy}
          style={bad ? { ...pwInput, borderColor: tokens.color.terracotta } : pwInput}
        />
        {help && (
          <div id={`${id}-help`} style={{ fontSize: "var(--fs-xs, 12px)", lineHeight: 1.45, color: tokens.color.muted, marginTop: 4 }}>
            {help}
          </div>
        )}
        {bad && (
          <div id={`${id}-err`} role="alert" style={pwErr}>
            {err.msg}
          </div>
        )}
      </div>
    );
  };

  const saving = status === "saving";
  return (
    <div style={card}>
      <h2 style={{ fontSize: 16, fontWeight: 600, lineHeight: 1.25, margin: "0 0 4px" }}>Password</h2>
      <div style={{ fontSize: 14, lineHeight: 1.5, color: tokens.color.muted, marginBottom: 16 }}>
        {name && `Signed in as ${name}. `}Changing your password signs you out on every other device. This one stays signed in.
      </div>
      {!open && (
        <button ref={toggleRef} type="button" className="tap44" aria-expanded={false} aria-controls="pw-form" onClick={() => setOpen(true)} style={btn}>
          Change password
        </button>
      )}
      {open && (
      <form id="pw-form" onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        {field("current", "pw-current", "Current password", "current-password")}
        {field("new", "pw-new", "New password", "new-password", "At least 10 characters.")}
        {field("confirm", "pw-confirm", "Confirm new password", "new-password")}
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <button
            type="submit"
            className="tap44"
            aria-disabled={saving || undefined}
            style={saving ? { ...btn, opacity: 0.6, cursor: "not-allowed" } : btn}
          >
            {saving ? "Changing…" : "Change password"}
          </button>
          <button type="button" className="tap44" onClick={close} disabled={saving} style={btnGhost}>
            Cancel
          </button>
          {status === "done" && (
            <span role="status" style={{ color: tokens.color.green, fontSize: "var(--fs-xs, 12px)" }}>
              Password changed. Other devices were signed out.
            </span>
          )}
          {err?.field === "form" && (
            <span role="alert" style={{ ...pwErr, marginTop: 0 }}>
              {err.msg}
            </span>
          )}
        </div>
      </form>
      )}
    </div>
  );
}
