"use client";

// The setup walkthrough's guide in the real chat (Phase 52, D-19..D-22). Static text and two
// prompts: nothing here is sent to the model or says what was saved.
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Bone } from "../components/Skeleton";
import { sectionTitle } from "../investments/sectionStyles";
import { APPROVAL_TEXT, finishSetup, pickAccount, prefillFor, saveSetup, skipFailedLine } from "../lib/setup";
import type { Account } from "../overview/AccountManager";
import { btnDark, btnGhost, tokens } from "../styles";

const t = tokens.color;

/** The look of an example question, shared with the chat's empty view. */
export const promptCard: React.CSSProperties = {
  background: t.card,
  border: `1px solid ${t.border2}`,
  borderRadius: tokens.radius.md,
  padding: 16,
  minHeight: 44,
  textAlign: "left",
  cursor: "pointer",
  fontFamily: "inherit",
  color: t.ink,
};

const small: React.CSSProperties = { fontSize: "var(--fs-xs, 12px)", color: t.muted3, lineHeight: 1.5 };
const body: React.CSSProperties = { fontSize: "var(--fs-body, 14px)", color: t.ink, lineHeight: 1.5 };
const textAction: React.CSSProperties = {
  ...body, border: 0, background: "none", padding: 0, minHeight: 44, cursor: "pointer",
  fontFamily: "inherit", fontWeight: 600, color: t.muted3,
};

export default function SetupStrip({ failed, onRetry, onFill }: {
  // The last run or the thread load failed, or a question has no answer (D-22: no health probe).
  failed: boolean;
  onRetry: () => void;
  // `unfinished`: the sentence the person has to complete before it can be sent.
  onFill: (text: string, unfinished: boolean) => void;
}) {
  const router = useRouter();
  // undefined: not answered yet. null: the list didn't load.
  const [accounts, setAccounts] = useState<Account[] | null | undefined>(undefined);
  const [pending, setPending] = useState<"finish" | "skip" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/accounts", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((rows) => setAccounts(Array.isArray(rows) ? rows : null))
      .catch(() => setAccounts(null));
  }, []);

  async function finish() {
    setPending("finish");
    setError(null);
    const refused = await finishSetup();
    if (!refused) return router.replace("/overview");
    setError(refused);
    setPending(null);
  }

  // Waits for the save: Overview would send an unsaved skip straight back into setup.
  async function skip() {
    setPending("skip");
    setError(null);
    const res = await saveSetup({ deferred: true });
    if ("setup" in res) return router.replace("/overview");
    setError(skipFailedLine(res.error));
    setPending(null);
  }

  const change = prefillFor(accounts ? (pickAccount(accounts)?.name ?? null) : null);
  // A list that didn't load says nothing about whether there is an account.
  const noAccount = !failed && !!accounts && !pickAccount(accounts);

  return (
    <section
      aria-labelledby="setup-strip-title"
      style={{ background: t.tintWarm, border: `1px solid ${t.border2}`, borderRadius: tokens.radius.md, padding: 16, marginBottom: 24, display: "flex", flexDirection: "column", gap: 16, overflowWrap: "anywhere" }}
    >
      <div>
        <p style={{ ...small, margin: "0 0 8px" }}>Step 3 of 3</p>
        <h2 id="setup-strip-title" style={{ ...sectionTitle, margin: 0 }}>
          {failed ? "The chat can't answer right now" : noAccount ? "Add an account first" : "Ask a question, then ask for a change"}
        </h2>
      </div>
      {failed || noAccount ? (
        <div style={{ ...body, display: "flex", flexDirection: "column", gap: 8 }}>
          {failed && <p style={{ margin: 0 }}>You can finish setup and use the chat later. This is how it works:</p>}
          <p style={{ margin: 0 }}>{APPROVAL_TEXT}</p>
        </div>
      ) : (
        <>
          <p style={{ ...body, margin: 0 }}>
            Choose one to put it in the box below, then choose Ask. For a change, monai shows a card first. Nothing is saved until you
            choose Approve.
          </p>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 8 }}>
            <button type="button" data-testid="setup-prompt" style={promptCard} onClick={() => onFill("What are my account balances?", false)}>
              <div style={small}>A question</div>
              <div style={body}>What are my account balances?</div>
            </button>
            {accounts === undefined ? (
              <Bone w="100%" h={80} />
            ) : (
              <button type="button" data-testid="setup-prompt" style={promptCard} onClick={() => onFill(change, true)}>
                <div style={small}>A change</div>
                <div style={body}>{change.trimEnd()}</div>
                <div style={{ ...small, marginTop: 4 }}>You add the amount and what it was for.</div>
              </button>
            )}
          </div>
        </>
      )}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", columnGap: 16, rowGap: 8 }}>
        {failed && (
          <button type="button" disabled={pending !== null} onClick={onRetry} style={{ ...btnGhost, minHeight: 44 }}>
            Ask again
          </button>
        )}
        {noAccount && (
          <Link href="/welcome?step=1" className="tap44" style={{ ...body, fontWeight: 600 }}>
            Add an account
          </Link>
        )}
        <button type="button" disabled={pending !== null} onClick={finish} style={{ ...btnDark, minHeight: 44 }}>
          {pending === "finish" ? "Finishing…" : "Finish"}
        </button>
        {!failed && !noAccount && (
          <Link href="/welcome?step=2" className="tap44" style={{ ...body, fontWeight: 600 }}>
            Back to step 2
          </Link>
        )}
        <button type="button" className="tap44" disabled={pending !== null} onClick={skip} style={textAction}>
          {pending === "skip" ? "Saving…" : "Skip setup for now"}
        </button>
      </div>
      {error && <p role="alert" style={{ ...small, color: t.terracottaText, margin: 0 }}>{error}</p>}
    </section>
  );
}
