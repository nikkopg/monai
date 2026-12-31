import { test, expect } from "@playwright/test";
import { NextRequest } from "next/server";
import { middleware } from "../middleware";
import { GET as proxyGET } from "../app/api/[...proxy]/route";
import { buildForwardHeaders } from "../app/lib/approverAllowlist";
import { cookieShaped, safeNext, sameOrigin, sessionFromCookieHeader, SESSION_COOKIE } from "../app/lib/session";

// Synthetic values only. A shaped token is 43 characters of [A-Za-z0-9_-].
const TOKEN = "SessionGateSyntheticToken".padEnd(43, "A");

test.describe("cookieShaped", () => {
  test("43 url-safe characters only", () => {
    expect(cookieShaped(TOKEN)).toBe(true);
    expect(cookieShaped("a-b_C".padEnd(43, "9"))).toBe(true);
    for (const bad of [TOKEN.slice(1), TOKEN + "A", TOKEN.slice(1) + ".", TOKEN.slice(1) + "+", TOKEN.slice(1) + "/", TOKEN.slice(1) + "=", "", undefined, null]) {
      expect(cookieShaped(bad), JSON.stringify(bad)).toBe(false);
    }
  });
});

test.describe("sessionFromCookieHeader", () => {
  test("returns only a shaped monai_session value", () => {
    expect(sessionFromCookieHeader(`monai_sidebar=1; ${SESSION_COOKIE}=${TOKEN}`)).toBe(TOKEN);
    expect(sessionFromCookieHeader(`${SESSION_COOKIE}=${TOKEN}; monai_sidebar=1`)).toBe(TOKEN);
    expect(sessionFromCookieHeader(`${SESSION_COOKIE}=${TOKEN.slice(1)}`)).toBeNull();
    expect(sessionFromCookieHeader("monai_sidebar=1")).toBeNull();
    expect(sessionFromCookieHeader(`x${SESSION_COOKIE}=${TOKEN}`)).toBeNull();
    expect(sessionFromCookieHeader(null)).toBeNull();
  });
});

test.describe("safeNext", () => {
  test("keeps same-origin paths, rejects everything else", () => {
    for (const ok of ["/overview", "/records?x=1", "/records?x=1#h"]) expect(safeNext(ok)).toBe(ok);
    const bad = [null, undefined, 5, "", "cashflow", "//evil.example", "/\\evil.example", "\\\\evil.example", "/\\/evil.example",
      "https://evil.example", "http:/evil.example", "javascript:alert(1)", " /overview", "/\tx", "/a\nb", "/\u0000x", "/café",
      "/login", "/login?next=/x", "/auth/login", "/reset/abc", "/" + "a".repeat(2100)];
    for (const b of bad) expect(safeNext(b), JSON.stringify(b)).toBe("/overview");
  });
});

test.describe("sameOrigin", () => {
  const h = (o: Record<string, string>) => new Headers(o);
  test("Origin must match Host; Referer only when Origin is absent", () => {
    expect(sameOrigin(h({ host: "localhost", origin: "http://localhost" }))).toBe(true);
    expect(sameOrigin(h({ host: "localhost", origin: "http://evil.example" }))).toBe(false);
    expect(sameOrigin(h({ host: "localhost", origin: "null" }))).toBe(false);
    // A no-referrer page (/reset/*) posts with Origin null; only the browser's same-origin mark lets it in.
    expect(sameOrigin(h({ host: "localhost", origin: "null", "sec-fetch-site": "same-origin" }))).toBe(true);
    expect(sameOrigin(h({ host: "localhost", origin: "null", "sec-fetch-site": "cross-site" }))).toBe(false);
    expect(sameOrigin(h({ host: "localhost", referer: "http://localhost/login" }))).toBe(true);
    expect(sameOrigin(h({ host: "localhost", referer: "http://evil.example/login" }))).toBe(false);
    expect(sameOrigin(h({ host: "localhost" }))).toBe(false);
  });
});

test.describe("forward headers: session", () => {
  const incoming = (cookie: string) =>
    new Headers({
      host: "127.0.0.1:3001",
      cookie,
      "X-Monai-Session": "spoof",
      "X-Monai-User": "9",
      MONAI_APPROVER_KEY: "forged-approver-synthetic",
      authorization: "Basic " + btoa("monai:pw-synthetic"),
      accept: "application/json",
    });
  test("the cookie's token is the only identity that reaches the backend", () => {
    const h = buildForwardHeaders(incoming(`monai_sidebar=1; ${SESSION_COOKIE}=${TOKEN}`), "api-synthetic", "", "GET", "transactions", "");
    expect(h.get("X-Monai-Session")).toBe(TOKEN);
    expect(h.has("X-Monai-User")).toBe(false);
    expect(h.has("cookie")).toBe(false);
    expect(h.has("authorization")).toBe(false);
    expect(h.has("MONAI_APPROVER_KEY")).toBe(false);
    expect(h.get("MONAI_API_KEY")).toBe("api-synthetic");
  });
  test("a malformed cookie sends no session at all", () => {
    const h = buildForwardHeaders(incoming(`${SESSION_COOKIE}=${TOKEN}.x`), "api-synthetic", "", "GET", "transactions", "");
    expect(h.has("X-Monai-Session")).toBe(false);
    expect(h.has("cookie")).toBe(false);
  });
});

// Request-level: a fresh context, explicit Cookie headers only. Only the three
// server-only /api paths ever get a shaped cookie here (they 404 before any fetch).
// Verifier finding (Phase 46): the gate and the forwarder once parsed the cookie
// differently, so these passed the gate yet went upstream key-only (as the admin).
test.describe("gate and forwarder agree on the token", () => {
  const BYPASS = {
    duplicate: `${SESSION_COOKIE}=x; ${SESSION_COOKIE}=${TOKEN}`,
    percent: `${SESSION_COOKIE}=${"%41".repeat(43)}`,
  };
  const req = (cookie: string) =>
    new NextRequest("http://localhost:3099/api/accounts", { headers: { cookie, host: "localhost:3099" } });

  for (const [name, cookie] of Object.entries(BYPASS)) {
    test(`${name}: middleware 401s and the proxy never calls the backend`, async () => {
      expect(middleware(req(cookie)).status).toBe(401);
      const orig = globalThis.fetch;
      let called = false;
      globalThis.fetch = (async () => { called = true; return new Response("{}"); }) as typeof fetch;
      try {
        const res = await proxyGET(req(cookie), { params: Promise.resolve({ proxy: ["accounts"] }) });
        expect(res.status).toBe(401);
        expect(called).toBe(false);
      } finally {
        globalThis.fetch = orig;
      }
    });
  }

  // T-46-25: Next hands the route segments decoded once, and the backend decodes
  // the path again, so an upstream URL built from raw segments let
  // /api/auth/%256Cogin reach /auth/login. The backend must see exactly the path
  // the proxy checked.
  test("the backend decodes to the same path the proxy checked", async () => {
    const orig = globalThis.fetch;
    const urls: string[] = [];
    globalThis.fetch = (async (u: unknown) => { urls.push(String(u)); return new Response("{}"); }) as typeof fetch;
    try {
      for (const proxy of [["auth", "%6Cogin"], ["auth", "reset%2Fcheck"], ["accounts"], ["holdings", "BBCA.JK"]]) {
        await proxyGET(req(`${SESSION_COOKIE}=${TOKEN}`), { params: Promise.resolve({ proxy }) });
        expect(decodeURIComponent(new URL(urls.pop()!).pathname), proxy.join("/")).toBe("/" + proxy.join("/"));
      }
    } finally {
      globalThis.fetch = orig;
    }
  });

  test("a well-formed cookie is forwarded as the session", async () => {
    const orig = globalThis.fetch;
    let sent: Headers | null = null;
    globalThis.fetch = (async (_u: unknown, init?: RequestInit) => { sent = new Headers(init?.headers); return new Response("{}"); }) as typeof fetch;
    try {
      const res = await proxyGET(req(`${SESSION_COOKIE}=${TOKEN}`), { params: Promise.resolve({ proxy: ["accounts"] }) });
      expect(res.status).toBe(200);
      expect(sent!.get("X-Monai-Session")).toBe(TOKEN);
    } finally {
      globalThis.fetch = orig;
    }
  });
});

test.describe("server", () => {
  test.use({ storageState: { cookies: [], origins: [] } });
  const cookie = { Cookie: `${SESSION_COOKIE}=${TOKEN}` };

  test("no cookie: /api is 401 with no Basic challenge, pages go to /login", async ({ request }) => {
    const api = await request.get("/api/ping", { maxRedirects: 0 });
    expect(api.status()).toBe(401);
    expect(api.headers()["www-authenticate"]).toBeUndefined();

    const page = await request.get("/overview", { maxRedirects: 0 });
    expect(page.status()).toBe(307);
    expect(new URL(page.headers()["location"]).pathname + new URL(page.headers()["location"]).search).toBe("/login?next=%2Foverview");

    const basic = await request.get("/overview", { headers: { Authorization: "Basic " + btoa("monai:pw-synthetic") }, maxRedirects: 0 });
    expect(basic.status()).toBe(307);
    expect(new URL(basic.headers()["location"]).pathname).toBe("/login");
  });

  test("reset paths are open and never leak the link", async ({ request }) => {
    const r = await request.get("/reset/abc", { maxRedirects: 0 });
    expect(r.status()).not.toBe(307);
    expect(r.headers()["referrer-policy"]).toBe("no-referrer");
    expect(r.headers()["cache-control"]).toContain("no-store");

    const post = await request.post("/auth/reset", { maxRedirects: 0 });
    expect(post.status()).not.toBe(307);
    expect(post.headers()["location"] ?? "").not.toContain("/login");
  });

  test("with a shaped cookie, a flagged /login renders and a plain one bounces", async ({ request }) => {
    for (const q of ["error=1", "expired=1", "out=1"]) {
      expect((await request.get(`/login?${q}`, { headers: cookie, maxRedirects: 0 })).status(), q).toBe(200);
    }
    const r = await request.get("/login?next=%2Frecords", { headers: cookie, maxRedirects: 0 });
    expect(r.status()).toBe(307);
    expect(new URL(r.headers()["location"]).pathname).toBe("/records");
  });

  test("server-only auth paths answer 404 through the proxy", async ({ request }) => {
    for (const p of ["/api/auth/login", "/api/auth/reset", "/api/auth/reset/check"]) {
      const r = await request.post(p, { headers: cookie, maxRedirects: 0 });
      expect(r.status(), p).toBe(404);
      // FastAPI says "Not Found"; this lower-case body is the proxy's own.
      expect(await r.json(), p).toEqual({ detail: "Not found" });
    }
  });
});
