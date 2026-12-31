/**
 * Form sign-in: POST /auth/login (not under /api, which is proxied to the
 * backend). A relay only: the backend checks the username and password, hashes,
 * throttles and issues the session token (AUTH-07); this route sets that token as
 * the monai_session cookie and redirects to a same-origin `next`. A failure goes
 * back to /login with error, slow or down plus the username (never the
 * password, which is never logged, echoed or put in a URL). Locations are
 * RELATIVE on purpose: req.url can carry the bind host (127.0.0.1) while the
 * browser used localhost.
 */
import { NextRequest, NextResponse } from "next/server";

import { cookieShaped, safeNext, sameOrigin, SESSION_COOKIE } from "../../lib/session";

const NO_STORE = { "Cache-Control": "no-store" };
const DAY = 86400;

const redirect = (to: string) => new NextResponse(null, { status: 303, headers: { Location: to, ...NO_STORE } });

// Behind tailscale serve the rightmost X-Forwarded-For entry is the browser (A3); it keys the per-address throttle.
const clientIp = (req: NextRequest) =>
  (req.headers.get("x-forwarded-for") ?? "").split(",").map((s) => s.trim()).filter(Boolean).pop() ?? "direct";

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return new NextResponse("Sign-in must come from monai itself.", { status: 403, headers: NO_STORE });
  let form: FormData | null = null;
  try {
    form = await req.formData();
  } catch {
    /* an unreadable body is an empty form */
  }
  const str = (k: string) => {
    const v = form?.get(k);
    return typeof v === "string" ? v : "";
  };
  const username = str("username");
  const password = str("password");
  const remember = form?.has("remember") ?? false;
  const next = safeNext(form?.get("next"));
  const back = (flag: "error" | "slow" | "down") =>
    redirect("/login?" + new URLSearchParams({ [flag]: "1", next, u: username.slice(0, 64) }));

  let res: Response;
  try {
    res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify({ username, password, remember, client_ip: clientIp(req) }),
      cache: "no-store",
      signal: AbortSignal.timeout(20000),
    });
  } catch {
    return back("down");
  }
  const body = (await res.json().catch(() => null)) as { token?: unknown; slowed?: unknown } | null;
  if (res.status === 401) return back(body?.slowed === true ? "slow" : "error");
  const token = typeof body?.token === "string" ? body.token : "";
  if (res.status !== 200 || !cookieShaped(token)) return back("down");

  const ok = redirect(next);
  ok.cookies.set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    secure: req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
    ...(remember ? { maxAge: 30 * DAY } : {}),
  });
  return ok;
}
