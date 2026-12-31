/**
 * Setup/reset link redemption: POST /auth/reset (not under /api). A relay like
 * /auth/login: the backend spends the link, sets the password, ends the user's
 * other sessions and issues a session token (AUTH-09); this route sets it as the
 * monai_session cookie (12 hours, not remembered) and lands on the default page.
 * Errors go back to /reset/<token> (the token already lives in that path) with
 * only e=short|long|mismatch|down. The password is never logged, echoed or put in
 * a URL. Locations are relative, as in the login route.
 */
import { NextRequest, NextResponse } from "next/server";

import { passwordProblem } from "../../lib/password";
import { cookieShaped, safeNext, sameOrigin, SESSION_COOKIE } from "../../lib/session";

const NO_STORE = { "Cache-Control": "no-store" };

const redirect = (to: string) => new NextResponse(null, { status: 303, headers: { Location: to, ...NO_STORE } });

const BACKEND_DETAIL: Record<string, "short" | "long"> = {
  "Use at least 10 characters.": "short",
  "Use 256 characters or fewer.": "long",
};

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return new NextResponse("Password changes must come from monai itself.", { status: 403, headers: NO_STORE });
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
  const back = (e?: "short" | "long" | "mismatch" | "down") => redirect(`/reset/${token}${e ? `?e=${e}` : ""}`);

  const password = str("password");
  const problem = passwordProblem(password, str("confirm"));
  if (problem) return back(problem);

  let res: Response;
  try {
    res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/reset`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify({ token, new_password: password }),
      cache: "no-store",
      signal: AbortSignal.timeout(10000),
    });
  } catch {
    return back("down");
  }
  const body = (await res.json().catch(() => null)) as { token?: unknown; detail?: unknown } | null;
  // 400 means used or invalid; the page says which.
  if (res.status === 400) return back();
  if (res.status === 422) return back(BACKEND_DETAIL[String(body?.detail)] ?? "down");
  const session = typeof body?.token === "string" ? body.token : "";
  if (res.status !== 200 || !cookieShaped(session)) return back("down");

  const ok = redirect(safeNext(undefined));
  ok.cookies.set(SESSION_COOKIE, session, {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    secure: req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
  });
  return ok;
}
