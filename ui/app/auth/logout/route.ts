/**
 * Sign out: POST /auth/logout ends the session on the backend, clears the cookie
 * and lands on /login?out=1. The cookie is cleared even when the backend cannot
 * be reached (the server session then expires on its own), so the browser never
 * stays looking signed in.
 */
import { NextRequest, NextResponse } from "next/server";

import { cookieShaped, sameOrigin, SESSION_COOKIE } from "../../lib/session";

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) {
    return new NextResponse("Sign-out must come from monai itself.", { status: 403, headers: { "Cache-Control": "no-store" } });
  }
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
  const res = new NextResponse(null, { status: 303, headers: { Location: "/login?out=1", "Cache-Control": "no-store" } });
  res.cookies.set(SESSION_COOKIE, "", {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    secure: req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
    maxAge: 0,
  });
  return res;
}
