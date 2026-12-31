import AuthCard from "../components/AuthCard";
import AuthForm from "../components/AuthForm";
import { safeNext } from "../lib/session";

export const metadata = { title: "Sign in · monai" };

type Query = Record<string, string | string[] | undefined>;
const first = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);
const flag = <K extends string>(q: Query, keys: readonly K[]): K | null => keys.find((k) => first(q[k]) === "1") ?? null;

// Server component on purpose: signing in is a plain HTML form POST, so it works
// with JavaScript off. React escapes u on render.
export default function LoginPage({ searchParams }: { searchParams: Query }) {
  return (
    <AuthCard title="Welcome back" subline="Sign in to open your ledger.">
      <AuthForm
        kind="login"
        next={safeNext(first(searchParams.next))}
        u={(first(searchParams.u) ?? "").slice(0, 64)}
        error={flag(searchParams, ["error", "slow", "down"] as const)}
        notice={flag(searchParams, ["expired", "out"] as const)}
      />
    </AuthCard>
  );
}
