import { randomUUID } from "node:crypto";

import { test, expect, type APIResponse } from "@playwright/test";

import fake from "./support/fake-auth-backend.cjs";

// Nothing is signed in here. The fake backend counts failures per username
// across parallel workers, so every failing test uses its own synthetic name.
test.use({ storageState: { cookies: [], origins: [] } });

const unique = (p: string) => `${p}-${randomUUID().slice(0, 8)}`;
const setCookie = (r: APIResponse) =>
  r.headersArray().filter((h) => h.name.toLowerCase() === "set-cookie").map((h) => h.value).join("\n");
const sessionOf = (r: APIResponse) => /monai_session=([^;]*)/.exec(setCookie(r))?.[1] ?? null;

test.describe("sign-in route", () => {
  const post = (request: import("@playwright/test").APIRequestContext, baseURL: string | undefined, form: Record<string, string>, origin = new URL(baseURL!).origin) =>
    request.post("/auth/login", { form, headers: { Origin: origin }, maxRedirects: 0 });

  test("right password in any case sets the session cookie; remember sets 30 days", async ({ request, baseURL }) => {
    const r = await post(request, baseURL, { username: "ADMIN", password: fake.PASSWORD, remember: "on", next: "/records" });
    expect(r.status()).toBe(303);
    expect(r.headers()["location"]).toBe("/records");
    const sc = setCookie(r);
    expect(sessionOf(r)).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(sc).toContain("HttpOnly");
    expect(sc.toLowerCase()).toContain("samesite=strict");
    expect(sc).toContain("Max-Age=2592000");

    const plain = await post(request, baseURL, { username: "admin", password: fake.PASSWORD });
    expect(plain.status()).toBe(303);
    expect(plain.headers()["location"]).toBe("/overview");
    expect(sessionOf(plain)).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(setCookie(plain)).not.toMatch(/max-age|expires/i);
  });

  test("wrong password goes back to /login with the username, never the password", async ({ request, baseURL }) => {
    const wrong = "wrong-password-synthetic-" + randomUUID().slice(0, 8);
    const r = await post(request, baseURL, { username: "alex", password: wrong, next: "/records" });
    expect(r.status()).toBe(303);
    expect(r.headers()["location"]).toBe("/login?error=1&next=%2Frecords&u=alex");
    expect(sessionOf(r)).toBeNull();
    expect(r.headersArray().map((h) => h.value).join("\n")).not.toContain(wrong);
    expect(await r.text()).not.toContain(wrong);
  });

  test("the sixth wrong try says slowed; a down backend says down; u is capped at 64", async ({ request, baseURL }) => {
    const name = unique("sam");
    let loc = "";
    for (let i = 0; i < 6; i++) {
      loc = (await post(request, baseURL, { username: name, password: "nope-synthetic" })).headers()["location"];
      if (i < 5) expect(new URL(loc, baseURL).searchParams.get("error"), `try ${i + 1}`).toBe("1");
    }
    const sixth = new URL(loc, baseURL).searchParams;
    expect(sixth.get("slow")).toBe("1");
    expect(sixth.get("error")).toBeNull();

    const down = new URL((await post(request, baseURL, { username: "down", password: "x" })).headers()["location"], baseURL);
    expect(down.searchParams.get("down")).toBe("1");

    const long = unique("x".repeat(80));
    const capped = new URL((await post(request, baseURL, { username: long, password: "x" })).headers()["location"], baseURL);
    expect(capped.searchParams.get("u")).toBe(long.slice(0, 64));
  });

  test("a cross-site form is refused", async ({ request, baseURL }) => {
    const r = await post(request, baseURL, { username: "admin", password: fake.PASSWORD }, "http://evil.example");
    expect(r.status()).toBe(403);
    expect(await r.text()).toBe("Sign-in must come from monai itself.");
    expect(sessionOf(r)).toBeNull();
  });

  test("the cookie carries the session through the proxy and nothing else does", async ({ request, baseURL }) => {
    const token = sessionOf(await post(request, baseURL, { username: "admin", password: fake.PASSWORD }));
    const me = await request.get("/api/auth/me", { headers: { Cookie: `monai_session=${token}` } });
    expect(me.status()).toBe(200);
    expect(await me.json()).toEqual({ username: "admin", display_name: null, is_admin: true, preferences: {} });

    // The fake answers 400 if a cookie, authorization or X-Monai-User header reaches it.
    const spoofed = await request.get("/api/auth/me", {
      headers: { Cookie: `monai_session=${token}`, "X-Monai-User": "9", "X-Monai-Session": fake.EXPIRED_TOKEN },
    });
    expect(spoofed.status()).toBe(200);

    const expired = await request.get("/api/auth/me", { headers: { Cookie: `monai_session=${fake.EXPIRED_TOKEN}` } });
    expect(expired.status()).toBe(401);
  });
});

// tailscale serve passes Host through and sets X-Forwarded-Proto; synthetic host.
const via = { Host: "box.example.ts.net", "X-Forwarded-Proto": "https" };

test("redirects keep the host the browser used (reverse proxy)", async ({ request }) => {
  const gate = await request.get("/overview", { headers: via, maxRedirects: 0 });
  expect(gate.status()).toBe(307);
  expect(gate.headers()["location"]).toBe("https://box.example.ts.net/login?next=%2Foverview");

  const signedIn = await request.get("/login?next=%2Frecords", {
    headers: { ...via, Cookie: `monai_session=${fake.SESSION_TOKEN}` },
    maxRedirects: 0,
  });
  expect(signedIn.status()).toBe(307);
  expect(signedIn.headers()["location"]).toBe("https://box.example.ts.net/records");
});

// ---------------------------------------------------------------------------
// The sign-in page (Task 3). Copy is the UI-SPEC's, byte for byte.
// ---------------------------------------------------------------------------
const ALERT = '[role="alert"]:not(#__next-route-announcer__)';
const WRONG = "That username or password didn't match. Try again.";
const SLOW = "That username or password didn't match. After several wrong tries, sign-in slows down. Wait a few seconds and try again.";
const DOWN = "monai couldn't reach its server. Try again in a minute.";
const EXPIRED = "Your session ended. Sign in again to pick up where you left off.";
const OUT = "You're signed out.";
const PENDING = "Still working. Repeated wrong tries are slowed down on purpose.";

const signIn = async (page: import("@playwright/test").Page, username: string, password: string) => {
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
};

test.describe("sign-in page", () => {
  test("protected page -> /login -> wrong password -> right password in capitals lands on next", async ({ page }) => {
    // The app page we land on must never reach the backend for real.
    const apiCalls: string[] = [];
    const authz: string[] = [];
    page.on("request", (r) => {
      if (r.headers()["authorization"]) authz.push(r.url());
    });
    await page.route("**/api/**", (route) => {
      apiCalls.push(route.request().url());
      return route.fulfill({ status: 503, body: "" });
    });

    await page.goto("/records");
    await expect(page).toHaveURL(/\/login\?next=%2Frecords$/);
    await expect(page.locator(".app-panel")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await expect(page.getByLabel("Username")).toBeFocused();
    expect(apiCalls).toEqual([]);

    await signIn(page, "alex", "wrong-password-synthetic");
    await expect(page).toHaveURL(/\/login\?error=1&next=%2Frecords&u=alex$/);
    await expect(page.locator(ALERT)).toHaveText(WRONG);
    await expect(page.locator(`${ALERT}#login-err`)).toHaveCount(1);
    const user = page.getByLabel("Username");
    const pw = page.getByLabel("Password", { exact: true });
    for (const f of [user, pw]) {
      await expect(f).toHaveAttribute("aria-invalid", "true");
      await expect(f).toHaveAttribute("aria-describedby", "login-err");
    }
    await expect(user).toHaveValue("alex");
    await expect(pw).toHaveValue("");
    await expect(pw).toBeFocused();
    expect(apiCalls).toEqual([]);

    await signIn(page, "ADMIN", fake.PASSWORD);
    await expect(page).toHaveURL(/\/records$/);
    await expect(page.locator(".app-panel")).toBeVisible();
    expect(authz).toEqual([]);
  });

  test("signs in with JavaScript disabled", async ({ browser, baseURL }) => {
    const context = await browser.newContext({ baseURL, javaScriptEnabled: false, storageState: { cookies: [], origins: [] } });
    try {
      const page = await context.newPage();
      await page.route("**/api/**", (route) => route.fulfill({ status: 503, body: "" }));
      await page.goto("/records");
      await expect(page).toHaveURL(/\/login\?next=%2Frecords$/);
      await signIn(page, "admin", fake.PASSWORD);
      await expect(page).toHaveURL(/\/records$/);
    } finally {
      await context.close();
    }
  });

  test("throttled and server-down messages", async ({ page }) => {
    const name = unique("sam");
    await page.goto("/login");
    for (let i = 0; i < 6; i++) await signIn(page, name, "nope-synthetic");
    await page.waitForURL(/[?&]slow=1/); // a busy dev server can take longer to load the page than expect() waits
    await expect(page.locator(ALERT)).toHaveText(SLOW);
    await signIn(page, "down", "nope-synthetic");
    await page.waitForURL(/[?&]down=1/);
    await expect(page.locator(ALERT)).toHaveText(DOWN);
  });

  test("expired and signed-out notices; unknown flags are ignored", async ({ page }) => {
    await page.goto("/login?expired=1");
    await expect(page.getByRole("status").filter({ hasText: EXPIRED })).toBeVisible();
    await page.goto("/login?out=1");
    await expect(page.getByRole("status").filter({ hasText: OUT })).toBeVisible();
    await page.goto("/login?weird=1");
    await expect(page.getByText(EXPIRED)).toHaveCount(0);
    await expect(page.getByText(OUT)).toHaveCount(0);
    await expect(page.locator(ALERT)).toHaveCount(0);
  });

  test("keep-me-signed-in is off by default and says what off means", async ({ page }) => {
    await page.goto("/login");
    await expect(page.getByLabel("Keep me signed in for 30 days")).not.toBeChecked();
    await expect(page.getByText("Otherwise you are signed out after 12 hours.")).toBeVisible();
    await expect(page.locator("input[placeholder]")).toHaveCount(0);
  });

  test("pending state: Signing in, aria-disabled, repeat clicks ignored, then the slow note", async ({ page }) => {
    await page.goto("/login");
    // The pending state is the client island's: wait for hydration before submitting.
    await page.waitForLoadState("networkidle");
    // Playwright blocks DOM queries while a document navigation is in flight, so a
    // held POST cannot be observed. Instead a window listener (it runs after React's
    // root listener) cancels the navigation, which looks to the page like a server
    // that never answers.
    await page.evaluate(() => {
      (window as unknown as { submits: number }).submits = 0;
      window.addEventListener("submit", (e) => {
        if (!e.defaultPrevented) (window as unknown as { submits: number }).submits++;
        e.preventDefault();
      });
    });
    await page.getByLabel("Username").fill(unique("sam"));
    await page.getByLabel("Password", { exact: true }).fill("nope-synthetic");
    await page.getByRole("button", { name: "Sign in" }).click();
    const button = page.getByRole("button", { name: "Signing in…" });
    await expect(button).toHaveAttribute("aria-disabled", "true");
    await expect(page.getByText(PENDING)).toHaveCount(0);
    await button.click({ force: true }); // Playwright treats aria-disabled as not clickable
    expect(await page.evaluate(() => (window as unknown as { submits: number }).submits)).toBe(1);
    await expect(page.getByRole("status").filter({ hasText: PENDING })).toBeVisible({ timeout: 3800 });
  });

  test("tab order is username, password, remember, sign in", async ({ page }) => {
    await page.goto("/login");
    await expect(page.getByLabel("Username")).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByLabel("Password", { exact: true })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByLabel("Keep me signed in for 30 days")).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Sign in" })).toBeFocused();
  });

  test("fits a 375px phone with 44px controls and 16px input text", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 740 });
    await page.goto("/login?error=1&u=alex");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    for (const el of [page.getByLabel("Username"), page.getByLabel("Password", { exact: true }), page.getByRole("button", { name: "Sign in" })]) {
      expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    for (const el of [page.getByLabel("Username"), page.getByLabel("Password", { exact: true })]) {
      expect(await el.evaluate((e) => getComputedStyle(e).fontSize)).toBe("16px");
    }
  });
});

// ---------------------------------------------------------------------------
// Sign out and identity (46-06). Each test signs in for its own token, so a
// sign out never ends the shared SESSION_TOKEN that parallel workers use.
// ---------------------------------------------------------------------------
type Ctx = import("@playwright/test").BrowserContext;
type Req = import("@playwright/test").APIRequestContext;

const freshToken = async (request: Req, baseURL: string | undefined) => {
  const r = await request.post("/auth/login", {
    form: { username: "admin", password: fake.PASSWORD },
    headers: { Origin: new URL(baseURL!).origin },
    maxRedirects: 0,
  });
  return sessionOf(r)!;
};
const addSession = (context: Ctx, value: string, extra: { name: string; value: string }[] = []) =>
  context.addCookies([{ name: "monai_session", value }, ...extra].map((c) => ({ ...c, domain: "127.0.0.1", path: "/" })));
const sessionCookie = async (context: Ctx) => (await context.cookies()).find((c) => c.name === "monai_session");
const meStatus = async (request: Req, token: string) =>
  (await request.get("/api/auth/me", { headers: { Cookie: `monai_session=${token}` } })).status();

test.describe("sign out and identity", () => {
  test("sidebar shows the name; Sign out ends the session and the old cookie is refused", async ({ page, context, request, baseURL }) => {
    const token = await freshToken(request, baseURL);
    expect(await meStatus(request, token)).toBe(200);
    await addSession(context, token);
    await page.goto("/overview");
    const side = page.locator(".app-sidebar");
    await expect(side.locator(".nav-identity-name")).toHaveText("admin");
    await side.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login\?out=1$/);
    await expect(page.getByRole("status").filter({ hasText: OUT })).toBeVisible();
    expect(await sessionCookie(context)).toBeUndefined();
    expect(await meStatus(request, token)).toBe(401);
  });

  test("a 401 that lands while Sign out is leaving doesn't turn it into 'session ended'", async ({ page, context, request, baseURL }) => {
    await addSession(context, await freshToken(request, baseURL));
    await page.goto("/records");
    await expect(page.locator(".app-sidebar .nav-identity-name")).toHaveText("admin");
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/auth/logout", async (route) => {
      await held;
      await route.continue().catch(() => {}); // already dropped if the page navigated elsewhere
    });
    // The session is over on the server and the page has not gone yet.
    await page.route("**/api/auth/me", (route) => route.fulfill({ status: 401, json: { detail: "synthetic" } }));
    // The late request has to start in the page: nothing can be evaluated there once it is leaving.
    await page.evaluate(() => addEventListener("submit", () => void setTimeout(() => void fetch("/api/auth/me"), 100)));
    const late = page.waitForResponse("**/api/auth/me");
    // Not awaited yet: the click waits for the navigation that is held below.
    const clicked = page.locator(".app-sidebar").getByRole("button", { name: "Sign out" }).click();
    await late;
    await page.waitForTimeout(500); // lets the session guard act on the 401
    release();
    await clicked;
    await expect(page).toHaveURL(/\/login\?out=1$/);
  });

  test("a backend that cannot end the session still signs the browser out", async ({ page, context }) => {
    await addSession(context, fake.DOWN_TOKEN);
    await page.goto("/overview");
    await page.locator(".app-sidebar").getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login\?out=1$/);
    await expect(page.getByRole("status").filter({ hasText: OUT })).toBeVisible();
    expect(await sessionCookie(context)).toBeUndefined();
  });

  test("signs out with JavaScript disabled", async ({ browser, baseURL, request }) => {
    const token = await freshToken(request, baseURL);
    const context = await browser.newContext({ baseURL, javaScriptEnabled: false, storageState: { cookies: [], origins: [] } });
    try {
      await addSession(context, token);
      const page = await context.newPage();
      await page.goto("/overview");
      await page.locator(".app-sidebar").getByRole("button", { name: "Sign out" }).click();
      await expect(page).toHaveURL(/\/login\?out=1$/);
      expect(await sessionCookie(context)).toBeUndefined();
      expect(await meStatus(request, token)).toBe(401);
    } finally {
      await context.close();
    }
  });

  test("collapsed sidebar: a 44px Sign out icon button and no name", async ({ page, context, request, baseURL }) => {
    const token = await freshToken(request, baseURL);
    await addSession(context, token, [{ name: "monai_sidebar", value: "1" }]);
    const me = page.waitForResponse("**/api/auth/me");
    await page.goto("/overview");
    await me;
    const side = page.locator(".app-sidebar");
    const out = side.getByRole("button", { name: "Sign out" });
    await expect(out).toHaveAttribute("title", "Sign out");
    const box = (await out.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
    await expect(side.locator(".nav-identity-name")).toHaveCount(0);
    await expect(side.getByText("admin")).toHaveCount(0);
    await out.click();
    await expect(page).toHaveURL(/\/login\?out=1$/);
    expect(await meStatus(request, token)).toBe(401);
  });

  test("phone dock More menu: Signed in as, Settings, Sign out; arrows move between items", async ({ page, context, request, baseURL }) => {
    const token = await freshToken(request, baseURL);
    await addSession(context, token);
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/overview");
    await page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "More" }).click();
    const menu = page.getByRole("menu");
    const line = menu.locator('[role="none"]').filter({ hasText: "Signed in as admin" });
    await expect(line).toHaveText("Signed in as admin");
    expect(await line.getAttribute("tabindex")).toBeNull();
    const items = menu.getByRole("menuitem");
    await expect(items).toHaveText(["Settings", "Sign out"]);
    // The identity line comes before the items.
    const order = await menu.evaluate((m) => {
      const all = Array.from(m.querySelectorAll('div[role="none"], [role="menuitem"]'));
      return all.map((e) => e.textContent?.trim());
    });
    expect(order).toEqual(["Signed in as admin", "Settings", "Sign out"]);
    const settings = page.getByRole("menuitem", { name: "Settings" });
    const out = page.getByRole("menuitem", { name: "Sign out" });
    await expect(settings).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(out).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(settings).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(out).toBeFocused();
    expect((await out.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/login\?out=1$/);
    expect(await meStatus(request, token)).toBe(401);
  });

  test("while /api/auth/me loads, Sign out is already in place and the name slot is empty", async ({ page, context }) => {
    await addSession(context, fake.SESSION_TOKEN);
    // Hold /me until the test has measured the loading state.
    let release!: () => void;
    let asked!: () => void;
    const held = new Promise<void>((r) => (release = r));
    const meAsked = new Promise<void>((r) => (asked = r));
    await page.route("**/api/auth/me", async (route) => {
      asked();
      await held;
      await route.continue();
    });
    await page.goto("/overview", { waitUntil: "domcontentloaded" });
    // The request is out, so the page is hydrated and still waiting on /me.
    await meAsked;
    const side = page.locator(".app-sidebar");
    const out = side.getByRole("button", { name: "Sign out" });
    await expect(out).toBeVisible();
    const name = side.locator(".nav-identity-name");
    await expect(name).toHaveText("");
    // The page can change height as its data loads, so measure the button
    // against the footer card in one layout pass.
    const place = () =>
      side.evaluate((el) => {
        const b = el.querySelector(".nav-signout")!.getBoundingClientRect();
        const c = el.querySelector(".footer-card")!.getBoundingClientRect();
        return { x: b.x, w: b.width, h: b.height, aboveCard: c.y - b.y };
      });
    const before = await place();
    release();
    await expect(name).toHaveText("admin");
    expect(await place()).toEqual(before);
  });

  test("a long display name stays on one line with an ellipsis and the full name in title", async ({ page, context }) => {
    await addSession(context, fake.SESSION_TOKEN);
    const long = ("Alex Example Synthetic Person " + "x".repeat(80)).slice(0, 80);
    await page.route("**/api/auth/me", (route) =>
      route.fulfill({ json: { username: "admin", display_name: long, is_admin: true } }),
    );
    await page.goto("/overview");
    const name = page.locator(".app-sidebar .nav-identity-name");
    await expect(name).toHaveText(long);
    await expect(name).toHaveAttribute("title", long);
    expect(await name.evaluate((e) => getComputedStyle(e).textOverflow)).toBe("ellipsis");
    expect(await name.evaluate((e) => getComputedStyle(e).whiteSpace)).toBe("nowrap");
    expect(await name.evaluate((e) => e.scrollWidth > e.clientWidth)).toBe(true);
  });
});

test("a session that ends mid-use returns to sign-in and then to the same page", async ({ page, context }) => {
  // Well shaped, so the middleware lets it through; the fake answers 401 for it.
  await addSession(context, fake.EXPIRED_TOKEN);
  await page.goto("/records");
  await expect(page).toHaveURL(/\/login\?expired=1&next=%2Frecords$/);
  await expect(page.getByRole("status").filter({ hasText: EXPIRED })).toBeVisible();
  await expect(page.locator(".app-panel")).toHaveCount(0);
  await signIn(page, "admin", fake.PASSWORD);
  await expect(page).toHaveURL(/\/records$/);
  await expect(page.locator(".app-panel")).toBeVisible();
});
