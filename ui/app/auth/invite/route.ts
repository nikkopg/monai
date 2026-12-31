/**
 * Invite redemption: POST /auth/invite (not under /api). A relay like /auth/reset:
 * the backend spends the invite, creates the account and issues a session token
 * (ADMIN-03); this route sets it as the monai_session cookie (12 hours, not
 * remembered) and lands on /welcome, the setup walkthrough. Errors go back to /invite/<token>
 * (the token already lives in that path) with e=taken|name|display|short|long|
 * mismatch|down, plus u and n (username and display name, 64 characters at most)
 * so only the password is retyped. The password is never logged, echoed or put in
 * a URL, and the invite stays unspent on every refusal.
 */
import { NextRequest, NextResponse } from "next/server";

import { passwordProblem } from "../../lib/password";
import { cookieShaped, sameOrigin, SESSION_COOKIE } from "../../lib/session";

const NO_STORE = { "Cache-Control": "no-store" };

const redirect = (to: string) => new NextResponse(null, { status: 303, headers: { Location: to, ...NO_STORE } });

type Code = "taken" | "name" | "display" | "short" | "long" | "mismatch" | "down";

const BACKEND_DETAIL: Record<string, Code> = {
  "That username is taken. Choose another.": "taken",
  "Use 3 to 32 letters, numbers, dots, dashes or underscores.": "name",
  "Use 64 characters or fewer, with no tabs or line breaks.": "display",
  "Use at least 10 characters.": "short",
  "Use 256 characters or fewer.": "long",
};

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return new NextResponse("Sign-up must come from monai itself.", { status: 403, headers: NO_STORE });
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
  const token = str("token");
  if (!cookieShaped(token)) return redirect("/login");
  const username = str("username");
  const displayName = str("display_name");
  const back = (e?: Code) => {
    const q = new URLSearchParams();
    if (e) q.set("e", e);
    if (username) q.set("u", username.slice(0, 64));
    if (displayName) q.set("n", displayName.slice(0, 64));
    const qs = q.toString();
    return redirect(`/invite/${token}${qs ? `?${qs}` : ""}`);
  };

  const pass = str("password");
  const problem = passwordProblem(pass, str("confirm"));
  if (problem) return back(problem);

  let res: Response;
  try {
    res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/invite`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify({ token, username, display_name: displayName || undefined, password: pass }),
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
  } catch {
    return back("down");
  }
  const body = (await res.json().catch(() => null)) as { token?: unknown; detail?: unknown } | null;
  // 400 means used, expired or invalid; the page says which. No u or n: nothing to refill on a dead link.
  if (res.status === 400) return redirect(`/invite/${token}`);
  if (res.status === 422) return back(BACKEND_DETAIL[String(body?.detail)] ?? "down");
  const session = typeof body?.token === "string" ? body.token : "";
  if (res.status !== 200 || !cookieShaped(session)) return back("down");

  const ok = redirect("/welcome");
  ok.cookies.set(SESSION_COOKIE, session, {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    secure: req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
  });
  return ok;
}
