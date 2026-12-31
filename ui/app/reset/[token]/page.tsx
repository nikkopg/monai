import AuthCard from "../../components/AuthCard";
import AuthForm, { type ResetError } from "../../components/AuthForm";
import { cookieShaped } from "../../lib/session";
import { tokens } from "../../styles";

// The token is the credential: render per request, never cache, never send it on as a Referer.
export const dynamic = "force-dynamic";
export const metadata = { title: "Set your password · monai", referrer: "no-referrer" };

type Query = Record<string, string | string[] | undefined>;
type Check = { state: "ok"; username: string } | { state: "used" | "invalid" | "down" };

const ERRORS: readonly ResetError[] = ["short", "long", "mismatch", "down"];

// Looks the link up without spending it; the token travels in a POST body, never a query string.
async function check(token: string): Promise<Check> {
  if (!cookieShaped(token)) return { state: "invalid" };
  try {
    const res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/reset/check`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify({ token }),
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
    const body = (await res.json().catch(() => null)) as { state?: unknown; username?: unknown } | null;
    if (res.status !== 200) return { state: "down" };
    if (body?.state === "ok" && typeof body.username === "string") return { state: "ok", username: body.username };
    if (body?.state === "used") return { state: "used" };
    return body?.state === "invalid" ? { state: "invalid" } : { state: "down" };
  } catch {
    return { state: "down" };
  }
}

const DEAD = {
  used: { title: "This link was already used", body: "Sign in with your username and password." },
  invalid: {
    title: "This link has expired or isn't valid",
    body: "Ask whoever sent it for a new one. On your own server, run the reset-link command again.",
  },
} as const;

export default async function ResetPage({ params, searchParams }: { params: { token: string }; searchParams: Query }) {
  const c = await check(params.token);
  if (c.state === "ok") {
    const e = searchParams.e;
    return (
      <AuthCard title="Set your password" subline={`Choose a new password for ${c.username}.`}>
        <AuthForm kind="reset" token={params.token} username={c.username} error={ERRORS.find((k) => k === e) ?? null} />
      </AuthCard>
    );
  }
  if (c.state === "down") {
    return (
      <AuthCard title="Set your password">
        <div role="alert" style={{ fontSize: 14, lineHeight: 1.5, color: tokens.color.terracottaText }}>
          monai couldn&apos;t reach its server. Your link still works. Try again in a minute.
        </div>
      </AuthCard>
    );
  }
  return (
    <AuthCard title={DEAD[c.state].title} subline={DEAD[c.state].body}>
      <a href="/login" className="tap44" style={{ fontSize: 14, lineHeight: 1.5, fontWeight: 600, color: tokens.color.green }}>
        Go to sign in
      </a>
    </AuthCard>
  );
}
