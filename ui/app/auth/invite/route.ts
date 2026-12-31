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
import { NextRequest } from "next/server";

import { passwordProblem } from "../../lib/password";
import { cookieShaped, sameOrigin } from "../../lib/session";
import { forbidden, postBackend, readForm, redirect, setSession, text } from "../relay";

type Code = "taken" | "name" | "display" | "short" | "long" | "mismatch" | "down";

const BACKEND_DETAIL: Record<string, Code> = {
  "That username is taken. Choose another.": "taken",
  "Use 3 to 32 letters, numbers, dots, dashes or underscores.": "name",
  "Use 64 characters or fewer, with no tabs or line breaks.": "display",
  "Use at least 10 characters.": "short",
  "Use 256 characters or fewer.": "long",
};

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return forbidden("Sign-up must come from monai itself.");
  const form = await readForm(req);
  const token = text(form, "token");
  if (!cookieShaped(token)) return redirect("/login");
  const username = text(form, "username");
  const displayName = text(form, "display_name");
  const back = (e?: Code) => {
    const q = new URLSearchParams();
    if (e) q.set("e", e);
    if (username) q.set("u", username.slice(0, 64));
    if (displayName) q.set("n", displayName.slice(0, 64));
    const qs = q.toString();
    return redirect(`/invite/${token}${qs ? `?${qs}` : ""}`);
  };

  const pass = text(form, "password");
  const problem = passwordProblem(pass, text(form, "confirm"));
  if (problem) return back(problem);

  const res = await postBackend("/auth/invite", { token, username, display_name: displayName || undefined, password: pass }, 10000);
  if (!res) return back("down");
  const { status, body } = res;
  // 400 means used, expired or invalid; the page says which. No u or n: nothing to refill on a dead link.
  if (status === 400) return redirect(`/invite/${token}`);
  if (status === 422) return back(BACKEND_DETAIL[String(body?.detail)] ?? "down");
  const session = typeof body?.token === "string" ? body.token : "";
  if (status !== 200 || !cookieShaped(session)) return back("down");

  return setSession(req, redirect("/welcome"), session);
}
