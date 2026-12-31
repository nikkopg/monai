/**
 * Shared by the /auth/* form routes and the reset and invite pages. Server code
 * only: it reads MONAI_API_KEY, so never import it from a "use client" file.
 * Nothing here logs. Each route keeps its own origin check, timeout and mapping
 * of backend answers.
 */
import { NextRequest, NextResponse } from "next/server";

import { SESSION_COOKIE } from "../lib/session";

const NO_STORE = { "Cache-Control": "no-store" };

/** 303 to a RELATIVE path on purpose: req.url can carry the bind host (127.0.0.1) while the browser used localhost. */
export const redirect = (to: string) => new NextResponse(null, { status: 303, headers: { Location: to, ...NO_STORE } });

export const forbidden = (message: string) => new NextResponse(message, { status: 403, headers: NO_STORE });

/** The posted form; an unreadable body is an empty form. */
export async function readForm(req: NextRequest): Promise<FormData> {
  try {
    return await req.formData();
  } catch {
    return new FormData();
  }
}

/** A text field's value; missing fields and files read as "". */
export const text = (form: FormData, name: string): string => {
  const v = form.get(name);
  return typeof v === "string" ? v : "";
};

/** POSTs JSON to the backend with the API key. null: unreachable or timed out. body is null when it isn't JSON. */
export async function postBackend(path: string, payload: object, timeoutMs: number) {
  try {
    const res = await fetch(`${process.env.MONAI_API || "http://127.0.0.1:8001"}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", MONAI_API_KEY: process.env.MONAI_API_KEY ?? "" },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
    return { status: res.status, body };
  } catch {
    return null;
  }
}

/** Sets the session cookie. No maxAge makes it a browser-session cookie; maxAge 0 clears it. */
export function setSession(req: NextRequest, res: NextResponse, token: string, age: { maxAge?: number } = {}) {
  res.cookies.set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "strict",
    path: "/",
    secure: req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https",
    ...age,
  });
  return res;
}
