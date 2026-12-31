/**
 * Server-side catch-all proxy route handler.
 *
 * Proxies all /api/* requests to the FastAPI backend, injecting the
 * MONAI_API_KEY header server-side. The key is read from process.env
 * on the server — it never reaches the browser JS bundle (D-07, T-01-06).
 *
 * Session gate (Phase 46): a request without a well-shaped monai_session cookie
 * gets 401 before any key is added; otherwise the cookie's token goes upstream
 * as X-Monai-Session and the backend decides who the caller is. The sign-in and
 * reset routes (auth/login, auth/reset, auth/reset/check) answer 404 here: only
 * the Next route handlers reach them, server to server.
 *
 * The approver key (MONAI_APPROVER_KEY) is also read server-side per request
 * and attached ONLY to the four allowlisted shapes (inbox list, approve,
 * reject, row skip; see lib/approverAllowlist.ts). Any client-supplied copy is
 * stripped from every incoming request first, and the header is omitted when
 * the key is unset (fail closed: the backend answers 401/403/503) or when the
 * request is not a same-origin one to a loopback Host (CSRF / DNS rebinding).
 *
 * IMPORTANT: Never expose the key via a NEXT_PUBLIC_ prefixed env var — that
 * prefix bakes the value into the browser bundle. This file must remain a
 * server component (no "use client" directive).
 *
 * SSE passthrough: /query-stream and threads/<uuid>/stream bypass
 * arrayBuffer() buffering and pass upstream.body (ReadableStream) directly to
 * NextResponse. All other routes use the buffer path (Pitfall 2 — RESEARCH.md);
 * a 204/205/304 gets a null body there, since NextResponse throws otherwise.
 */

// Force dynamic rendering — prevents Next.js from statically optimising the
// route in a way that would buffer the SSE stream (Assumption A4 — RESEARCH.md).
export const dynamic = "force-dynamic";

import { NextRequest, NextResponse } from "next/server";
import { buildForwardHeaders, extOriginAllowed, uploadOriginAllowed } from "../../lib/approverAllowlist";
import { isNullBodyStatus, isStreamPath } from "../../lib/proxyStream";
import { sessionFromCookieHeader } from "../../lib/session";

const BACKEND = process.env.MONAI_API || "http://127.0.0.1:8001";
const API_KEY = process.env.MONAI_API_KEY || "";
const SERVER_ONLY = new Set(["auth/login", "auth/reset", "auth/reset/check", "auth/invite", "auth/invite/check"]);

/**
 * Forward a Next.js request to the FastAPI backend with the injected API key.
 *
 * @param req     - Incoming Next.js request
 * @param segments - Catch-all path segments after /api/ (e.g. ["transactions"])
 */
async function forwardRequest(
  req: NextRequest,
  segments: string[]
): Promise<NextResponse> {
  // Same cookie-shape check as middleware.ts, re-checked here so the key is never
  // injected for a caller without a session even if the middleware is bypassed
  // (CVE-2025-29927). A key-only backend request is the admin, so this comes first.
  // Gate on the exact token buildForwardHeaders forwards: Next's req.cookies decodes
  // and keeps the last duplicate, so it could pass a request that then went key-only.
  if (!sessionFromCookieHeader(req.headers.get("cookie"))) {
    return NextResponse.json({ detail: "Not signed in" }, { status: 401, headers: { "Cache-Control": "no-store" } });
  }

  // Reconstruct target URL: backend + path segments + original query string
  const path = segments.join("/");
  // Server-to-server only: the Next route handlers call these, so a browser can
  // never choose its own client_ip for the sign-in throttle.
  if (SERVER_ONLY.has(path)) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  const search = req.nextUrl.search;
  // Segments arrive decoded once and the backend decodes again, so re-encode them:
  // the backend must route on exactly the `path` checked here (T-46-25).
  const targetUrl = `${BACKEND}/${segments.map(encodeURIComponent).join("/")}${search}`;

  // Determine if this is the SSE streaming endpoint BEFORE reading body or
  // touching arrayBuffer — the isStream flag gates which response path we take.
  // Must be computed here so we can pass upstream.body through without consuming it.
  const isStream = isStreamPath(path);

  const method = req.method.toUpperCase();

  // A cross-site form must not upload through the key-injecting proxy (RESEARCH A3):
  // refuse before the body is read.
  if (!uploadOriginAllowed(method, path, req.headers)) {
    return NextResponse.json({ detail: "Uploads must come from monai itself." }, { status: 403 });
  }
  // Same for creating or changing an external MCP server, a thread's server set
  // or an approval (PC-08): refuse a cross-site caller before the body is read.
  if (!extOriginAllowed(method, path, req.headers)) {
    return NextResponse.json({ detail: "External MCP changes must come from monai itself." }, { status: 403 });
  }

  // Inject the API key; strip any client approver header, then attach the
  // server's only on allowlisted shapes. The approver key is read per request
  // (not a module const) so dev hot reload never sees a stale value.
  const headers = buildForwardHeaders(
    req.headers,
    API_KEY,
    process.env.MONAI_APPROVER_KEY || "",
    method,
    path,
    search
  );

  // Read body for methods that carry one (not GET/HEAD)
  let body: ArrayBuffer | null = null;
  if (method !== "GET" && method !== "HEAD") {
    body = await req.arrayBuffer();
  }

  let upstream: Response;
  try {
    upstream = await fetch(targetUrl, {
      method,
      headers,
      body: body !== null ? body : undefined,
      // Do not follow redirects — pass them through to the client
      redirect: "manual",
      // A browser abort ends only this request's subscriber; the backend keeps
      // the run going (36 D-06). The cancel route is the only Stop (D-12).
      signal: req.signal,
    });
  } catch {
    // A browser abort (Stop) nobody is waiting for; anything else is a backend
    // that cannot be reached, which the chat page maps to its connection copy.
    if (req.signal.aborted) return new NextResponse(null, { status: 499 });
    return NextResponse.json({ detail: "backend unreachable" }, { status: 502 });
  }

  // SSE passthrough — pass ReadableStream directly without calling arrayBuffer().
  // Calling arrayBuffer() on a stream consumes it and blocks SSE delivery until
  // the agent finishes, defeating progressive step events (Pitfall 2 — RESEARCH.md).
  if (isStream && upstream.body) {
    return new NextResponse(upstream.body, {
      status: upstream.status,
      headers: upstream.headers,
    });
  }

  // Non-streaming: original buffer path (all other routes unchanged)
  const responseBody = isNullBodyStatus(upstream.status)
    ? null
    : await upstream.arrayBuffer();
  const responseHeaders = new Headers(upstream.headers);

  return new NextResponse(responseBody, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

// ---------------------------------------------------------------------------
// HTTP method exports — Next.js App Router requires named exports per method
// ---------------------------------------------------------------------------

export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ proxy: string[] }> }
): Promise<NextResponse> {
  const { proxy } = await params;
  return forwardRequest(req, proxy);
}

export async function POST(
  req: NextRequest,
  { params }: { params: Promise<{ proxy: string[] }> }
): Promise<NextResponse> {
  const { proxy } = await params;
  return forwardRequest(req, proxy);
}

export async function PUT(
  req: NextRequest,
  { params }: { params: Promise<{ proxy: string[] }> }
): Promise<NextResponse> {
  const { proxy } = await params;
  return forwardRequest(req, proxy);
}

export async function PATCH(
  req: NextRequest,
  { params }: { params: Promise<{ proxy: string[] }> }
): Promise<NextResponse> {
  const { proxy } = await params;
  return forwardRequest(req, proxy);
}

export async function DELETE(
  req: NextRequest,
  { params }: { params: Promise<{ proxy: string[] }> }
): Promise<NextResponse> {
  const { proxy } = await params;
  return forwardRequest(req, proxy);
}
