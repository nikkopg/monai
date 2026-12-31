/**
 * Form sign-in: POST /auth/login (not under /api, which is proxied to the
 * backend). A relay only: the backend checks the username and password, hashes,
 * throttles and issues the session token (AUTH-07); this route sets that token as
 * the monai_session cookie and redirects to a same-origin `next`. A failure goes
 * back to /login with error, slow or down plus the username (never the
 * password, which is never logged, echoed or put in a URL).
 */
import { NextRequest } from "next/server";

import { cookieShaped, safeNext, sameOrigin } from "../../lib/session";
import { forbidden, postBackend, readForm, redirect, setSession, text } from "../relay";

const DAY = 86400;

// Behind tailscale serve the rightmost X-Forwarded-For entry is the browser (A3); it keys the per-address throttle.
const clientIp = (req: NextRequest) =>
  (req.headers.get("x-forwarded-for") ?? "").split(",").map((s) => s.trim()).filter(Boolean).pop() ?? "direct";

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return forbidden("Sign-in must come from monai itself.");
  const form = await readForm(req);
  const username = text(form, "username");
  const password = text(form, "password");
  const remember = form.has("remember");
  const next = safeNext(form.get("next"));
  const back = (flag: "error" | "slow" | "down") =>
    redirect("/login?" + new URLSearchParams({ [flag]: "1", next, u: username.slice(0, 64) }));

  const res = await postBackend("/auth/login", { username, password, remember, client_ip: clientIp(req) }, 20000);
  if (!res) return back("down");
  const { status, body } = res;
  if (status === 401) return back(body?.slowed === true ? "slow" : "error");
  const token = typeof body?.token === "string" ? body.token : "";
  if (status !== 200 || !cookieShaped(token)) return back("down");

  return setSession(req, redirect(next), token, remember ? { maxAge: 30 * DAY } : {});
}
