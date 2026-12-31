/**
 * Session cookie helpers (Phase 46). Replaces the old shared-password module for
 * everything a session gate needs. Edge-safe: no Node built-ins. The cookie holds
 * the backend's opaque session token; only its shape is checked here, the backend
 * decides whether it is valid.
 */

export const SESSION_COOKIE = "monai_session";

// The backend issues secrets.token_urlsafe(32): 43 url-safe base64 characters (A5).
export const SESSION_SHAPE = /^[A-Za-z0-9_-]{43}$/;

export const cookieShaped = (v: string | null | undefined): boolean => !!v && SESSION_SHAPE.test(v);

/** The monai_session value from a raw Cookie header, only when it is well shaped. */
export function sessionFromCookieHeader(header: string | null): string | null {
  for (const pair of (header ?? "").split(";")) {
    const i = pair.indexOf("=");
    if (i >= 0 && pair.slice(0, i).trim() === SESSION_COOKIE) {
      const v = pair.slice(i + 1).trim();
      return cookieShaped(v) ? v : null;
    }
  }
  return null;
}

/** A redirect target that can only be a same-origin path (never /login, /auth/* or /reset/*, to avoid loops and link leaks). */
export function safeNext(raw: unknown): string {
  const dflt = "/overview";
  if (typeof raw !== "string" || raw.length > 2048 || !/^[\x21-\x7E]+$/.test(raw) || raw.includes("\\")) return dflt;
  if (raw[0] !== "/" || raw[1] === "/") return dflt;
  try {
    const u = new URL(raw, "http://n.invalid");
    if (
      u.origin !== "http://n.invalid" ||
      u.pathname === "/login" ||
      u.pathname.startsWith("/auth/") ||
      u.pathname.startsWith("/reset/")
    )
      return dflt;
  } catch {
    return dflt;
  }
  return raw;
}

/** CSRF guard for the form POSTs: Origin (Referer only when Origin is absent) must be the Host. */
export function sameOrigin(headers: Headers): boolean {
  const host = (headers.get("host") ?? "").toLowerCase();
  const src = headers.get("origin") ?? headers.get("referer");
  // A page sent with Referrer-Policy: no-referrer (/reset/*) posts its forms with Origin "null";
  // Sec-Fetch-Site is set by the browser and cannot be forged by another site.
  if (src === "null") return headers.get("sec-fetch-site") === "same-origin";
  if (!host || !src) return false;
  try {
    return new URL(src).host.toLowerCase() === host;
  } catch {
    return false; // includes Origin "null"
  }
}
