import { cookies } from "next/headers";

import AuthCard from "../../components/AuthCard";
import AuthForm from "../../components/AuthForm";
import { cookieShaped, SESSION_COOKIE } from "../../lib/session";
import { notice, tokens } from "../../styles";

// The token is the credential: render per request, never cache, never send it on as a Referer.
export const dynamic = "force-dynamic";
export const metadata = { title: "Create your account · monai", referrer: "no-referrer" };

type Query = Record<string, string | string[] | undefined>;
type State = "ok" | "used" | "expired" | "invalid" | "down";

// Looks the invite up without spending it; the token travels in a POST body, never a query string.
async function check(token: string): Promise<State> {
  if (!cookieShaped(token)) return "invalid";
  try {
    const res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/invite/check`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify({ token }),
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    const body = (await res.json().catch(() => null)) as { state?: unknown } | null;
    if (res.status !== 200) return "down";
    const s = body?.state;
    return s === "ok" || s === "used" || s === "expired" || s === "invalid" ? s : "down";
  } catch {
    return "down";
  }
}

const DEAD = {
  used: { title: "This invite was already used", body: "If that was you, sign in with your username and password. If not, ask the admin for a new invite." },
  expired: { title: "This invite has expired", body: "Invites work for 72 hours. Ask the admin for a new one." },
  invalid: { title: "This invite isn't valid", body: "The link may be incomplete, or the admin took it back. Ask the admin for a new one." },
} as const;

const first = (v: string | string[] | undefined) => (typeof v === "string" ? v : "");

export default async function InvitePage({ params, searchParams }: { params: { token: string }; searchParams: Query }) {
  const state = await check(params.token);
  if (state === "ok") {
    return (
      <AuthCard title="Create your account" subline="You've been invited to this monai. Choose a username and password to sign in with.">
        {/* Shape only, like the middleware: redeeming replaces whatever session this browser holds. */}
        {cookieShaped(cookies().get(SESSION_COOKIE)?.value) && (
          <div role="status" style={{ ...notice, color: tokens.color.text, marginBottom: 16 }}>
            This browser is signed in to monai. Creating this account replaces that session.
          </div>
        )}
        <AuthForm
          kind="invite"
          token={params.token}
          error={first(searchParams.e)}
          username={first(searchParams.u).slice(0, 64)}
          displayName={first(searchParams.n).slice(0, 64)}
        />
      </AuthCard>
    );
  }
  if (state === "down") {
    return (
      <AuthCard title="Create your account">
        <div role="alert" style={{ fontSize: 14, lineHeight: 1.5, color: tokens.color.terracottaText }}>
          monai couldn&apos;t reach its server. Your invite still works. Try again in a minute.
        </div>
      </AuthCard>
    );
  }
  return (
    <AuthCard title={DEAD[state].title} subline={DEAD[state].body}>
      <a href="/login" className="tap44" style={{ fontSize: 14, lineHeight: 1.5, fontWeight: 600, color: tokens.color.green }}>
        Go to sign in
      </a>
    </AuthCard>
  );
}
