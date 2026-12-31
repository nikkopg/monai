/**
 * Sign out: POST /auth/logout ends the session on the backend, clears the cookie
 * and lands on /login?out=1. The cookie is cleared even when the backend cannot
 * be reached (the server session then expires on its own), so the browser never
 * stays looking signed in.
 */
import { NextRequest } from "next/server";

import { cookieShaped, sameOrigin, SESSION_COOKIE } from "../../lib/session";
import { forbidden, redirect, setSession } from "../relay";

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return forbidden("Sign-out must come from monai itself.");
  const token = req.cookies.get(SESSION_COOKIE)?.value;
  if (cookieShaped(token)) {
    try {
      await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}/auth/logout`, {
        method: "POST",
        headers: { MONAI_API_KEY: process.env.MONAI_API_KEY ?? "", "X-Monai-Session": token! },
        cache: "no-store",
        signal: AbortSignal.timeout(5000),
      });
    } catch {
      /* unreachable backend: still clear the cookie below */
    }
  }
  return setSession(req, redirect("/login?out=1"), "", { maxAge: 0 });
}
