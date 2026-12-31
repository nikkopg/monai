/**
 * Cookie-shape pre-filter in front of every page and the /api proxy (Phase 46,
 * owner ruling R12). It only checks that a monai_session cookie of the right
 * shape exists; the proxy route re-checks it before adding any key, and the
 * backend checks the session itself on every route (CVE-2025-29927 defence in
 * depth on Next 14.2.35). HTTP Basic authenticates nothing. Without a cookie,
 * pages go to /login and /api answers 401 with no WWW-Authenticate header, so
 * no browser prompt appears.
 */
import { NextRequest, NextResponse } from "next/server";

import { safeNext, sessionFromCookieHeader } from "./app/lib/session";

// /_next/ is build assets, the image optimiser and dev HMR: no ledger data.
export const config = { matcher: "/((?!_next/|favicon.ico).*)" };

// Exact paths only; /reset/ and /invite/ are the prefix rules, below.
const OPEN = new Set(["/login", "/auth/login", "/auth/logout", "/auth/reset", "/auth/invite"]);
// A /login carrying any of these must render the form: a well-shaped but ended
// session would otherwise loop between /login and a 401.
const LOGIN_FLAGS = ["error", "slow", "down", "expired", "out"];

// Next 14's middleware adapter parses Location with no base, so a relative Location is a 500 (unlike the
// relative ones in app/auth/login/route.ts). req.nextUrl carries the bind host; Host is the one the browser used.
function redirectTo(req: NextRequest, path: string) {
  const url = new URL(path, req.nextUrl);
  const host = req.headers.get("host");
  if (host) {
    url.port = ""; // a host without a port would otherwise keep the bind port
    url.host = host;
  }
  return NextResponse.redirect(url);
}

export function middleware(req: NextRequest) {
  const { pathname, search, searchParams } = req.nextUrl;
  // A reset or invite link is open signed in or not (it may replace a session); the token is in the path.
  if (pathname.startsWith("/reset/") || pathname.startsWith("/invite/")) {
    const res = NextResponse.next();
    res.headers.set("Referrer-Policy", "no-referrer");
    res.headers.set("Cache-Control", "no-store");
    return res;
  }
  // Same parser as the proxy forwarder, so the gate and the forwarded token never disagree.
  if (sessionFromCookieHeader(req.headers.get("cookie"))) {
    if (pathname === "/login" && req.method === "GET" && !LOGIN_FLAGS.some((f) => searchParams.has(f))) {
      return redirectTo(req, safeNext(searchParams.get("next")));
    }
    return NextResponse.next();
  }
  if (OPEN.has(pathname)) return NextResponse.next();
  if (pathname === "/api" || pathname.startsWith("/api/")) {
    return NextResponse.json({ detail: "Not signed in" }, { status: 401, headers: { "Cache-Control": "no-store" } });
  }
  return redirectTo(req, "/login?" + new URLSearchParams({ next: pathname + search }));
}
