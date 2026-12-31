/**
 * Setup/reset link redemption: POST /auth/reset (not under /api). A relay like
 * /auth/login: the backend spends the link, sets the password, ends the user's
 * other sessions and issues a session token (AUTH-09); this route sets it as the
 * monai_session cookie (12 hours, not remembered) and lands on the default page.
 * Errors go back to /reset/<token> (the token already lives in that path) with
 * only e=short|long|mismatch|down. The password is never logged, echoed or put in
 * a URL.
 */
import { NextRequest } from "next/server";

import { passwordProblem } from "../../lib/password";
import { cookieShaped, safeNext, sameOrigin } from "../../lib/session";
import { forbidden, postBackend, readForm, redirect, setSession, text } from "../relay";

const BACKEND_DETAIL: Record<string, "short" | "long"> = {
  "Use at least 10 characters.": "short",
  "Use 256 characters or fewer.": "long",
};

export async function POST(req: NextRequest) {
  if (!sameOrigin(req.headers)) return forbidden("Password changes must come from monai itself.");
  const form = await readForm(req);
  const token = text(form, "token");
  if (!cookieShaped(token)) return redirect("/login");
  const back = (e?: "short" | "long" | "mismatch" | "down") => redirect(`/reset/${token}${e ? `?e=${e}` : ""}`);

  const password = text(form, "password");
  const problem = passwordProblem(password, text(form, "confirm"));
  if (problem) return back(problem);

  const res = await postBackend("/auth/reset", { token, new_password: password }, 10000);
  if (!res) return back("down");
  const { status, body } = res;
  // 400 means used or invalid; the page says which.
  if (status === 400) return back();
  if (status === 422) return back(BACKEND_DETAIL[String(body?.detail)] ?? "down");
  const session = typeof body?.token === "string" ? body.token : "";
  if (status !== 200 || !cookieShaped(session)) return back("down");

  return setSession(req, redirect(safeNext(undefined)), session);
}
