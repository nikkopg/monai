import { randomBytes } from "node:crypto";

import { test, expect, type Page } from "@playwright/test";

import fake from "./support/fake-auth-backend.cjs";

// The one-time setup/reset link (Phase 46, AUTH-09). The fake backend answers
// RESET_OK as a live link for "admin", RESET_USED as spent and anything else as
// invalid; it is stateless, so RESET_OK can be redeemed by parallel tests.
// Passwords are generated per test.
test.use({ storageState: { cookies: [], origins: [] } });

const pw = (n: number) => randomBytes(n).toString("base64url").slice(0, n);
const OK = `/reset/${fake.RESET_OK}`;
const SHORT = "Use at least 10 characters.";
const MISMATCH = "The two passwords don't match.";
const newPw = (page: Page) => page.getByLabel("New password", { exact: true });
const confirmPw = (page: Page) => page.getByLabel("Confirm new password");

// The client mirror is the island's: wait for hydration, and count what reaches /auth/reset.
async function openHydrated(page: Page) {
  const posts: string[] = [];
  await page.route("**/auth/reset", (route) => {
    posts.push(route.request().method());
    return route.continue();
  });
  await page.goto(OK);
  await page.waitForLoadState("networkidle");
  return posts;
}

test("a live link shows the form for its account, with no referrer", async ({ page }) => {
  const res = await page.goto(OK);
  expect(res?.headers()["referrer-policy"]).toBe("no-referrer");
  expect(res?.headers()["cache-control"]).toContain("no-store");
  await expect(page).toHaveTitle("Set your password · monai");
  await expect(page.getByRole("heading", { level: 1, name: "Set your password" })).toBeVisible();
  await expect(page.getByText("Choose a new password for admin.")).toBeVisible();
  const user = page.getByLabel("Username");
  await expect(user).toHaveValue("admin");
  await expect(user).toHaveAttribute("readonly", "");
  await expect(user).toHaveAttribute("autocomplete", "username");
  for (const f of [newPw(page), confirmPw(page)]) {
    await expect(f).toHaveAttribute("type", "password");
    await expect(f).toHaveAttribute("autocomplete", "new-password");
  }
  await expect(newPw(page)).toHaveAccessibleDescription(/At least 10 characters\. Any characters are fine\./);
  await expect(page.locator('input[type="hidden"][name="token"]')).toHaveValue(fake.RESET_OK);
  await expect(page.locator("form")).toHaveAttribute("action", "/auth/reset");
  await expect(page.getByRole("button", { name: "Set password" })).toBeVisible();
});

test("setting a password signs in and lands on the default page", async ({ page, context }) => {
  await openHydrated(page);
  const p = pw(16);
  await newPw(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(page).toHaveURL(/\/overview$/);
  const cookie = (await context.cookies()).find((c) => c.name === "monai_session");
  expect(cookie?.value).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(cookie?.httpOnly).toBe(true);
  expect(cookie?.sameSite).toBe("Strict");
  expect(cookie?.expires).toBe(-1); // a session cookie: a redeemed link is not "remembered"
});

test("too short: the message sits under New password, which takes focus; nothing is sent", async ({ page }) => {
  const posts = await openHydrated(page);
  const p = pw(9);
  await newPw(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(newPw(page)).toHaveAccessibleDescription(new RegExp(SHORT));
  await expect(newPw(page)).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("alert").filter({ hasText: SHORT })).toBeVisible();
  await expect(newPw(page)).toBeFocused();
  await expect(confirmPw(page)).not.toHaveAttribute("aria-invalid", "true");
  expect(posts).toEqual([]);
});

test("code points count, not UTF-16 units: nine emoji are too short", async ({ page }) => {
  const posts = await openHydrated(page);
  const p = "\u{1F511}".repeat(9); // 18 UTF-16 units, 9 characters
  await newPw(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(newPw(page)).toHaveAccessibleDescription(new RegExp(SHORT));
  expect(posts).toEqual([]);
});

test("a different confirm shows the mismatch under Confirm", async ({ page }) => {
  const posts = await openHydrated(page);
  await newPw(page).fill(pw(16));
  await confirmPw(page).fill(pw(16));
  await page.getByRole("button", { name: "Set password" }).click();
  await expect(confirmPw(page)).toHaveAccessibleDescription(new RegExp(MISMATCH));
  await expect(confirmPw(page)).toHaveAttribute("aria-invalid", "true");
  await expect(confirmPw(page)).toBeFocused();
  await expect(newPw(page)).not.toHaveAttribute("aria-invalid", "true");
  expect(posts).toEqual([]);
});

test("pending: Saving…, aria-disabled, a repeat click submits nothing", async ({ page }) => {
  await openHydrated(page);
  // As in login.spec: a window listener cancels the navigation so the pending state can be observed.
  await page.evaluate(() => {
    (window as unknown as { submits: number }).submits = 0;
    window.addEventListener("submit", (e) => {
      if (!e.defaultPrevented) (window as unknown as { submits: number }).submits++;
      e.preventDefault();
    });
  });
  const p = pw(16);
  await newPw(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Set password" }).click();
  const button = page.getByRole("button", { name: "Saving…" });
  await expect(button).toHaveAttribute("aria-disabled", "true");
  await button.click({ force: true });
  expect(await page.evaluate(() => (window as unknown as { submits: number }).submits)).toBe(1);
});

test.describe("with JavaScript off", () => {
  test.use({ javaScriptEnabled: false });

  test("the server checks too and comes back with the same message", async ({ page }) => {
    await page.goto(OK);
    const p = pw(9);
    await newPw(page).fill(p);
    await confirmPw(page).fill(p);
    await page.getByRole("button", { name: "Set password" }).click();
    await expect(page).toHaveURL(`${OK}?e=short`);
    await expect(newPw(page)).toHaveAccessibleDescription(new RegExp(SHORT));
  });

  test("a mismatch comes back under Confirm", async ({ page }) => {
    await page.goto(OK);
    await newPw(page).fill(pw(16));
    await confirmPw(page).fill(pw(16));
    await page.getByRole("button", { name: "Set password" }).click();
    await expect(page).toHaveURL(`${OK}?e=mismatch`);
    await expect(confirmPw(page)).toHaveAccessibleDescription(new RegExp(MISMATCH));
  });
});

test("a spent link says so and offers sign-in, no form", async ({ page }) => {
  await page.goto(`/reset/${fake.RESET_USED}`);
  await expect(page.getByRole("heading", { level: 1, name: "This link was already used" })).toBeVisible();
  await expect(page.getByText("Sign in with your username and password.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to sign in" })).toHaveAttribute("href", "/login");
  await expect(page.locator("form")).toHaveCount(0);
});

test("an unknown or malformed token says expired or not valid", async ({ page }) => {
  for (const token of [randomBytes(32).toString("base64url"), "abc"]) {
    await page.goto(`/reset/${token}`);
    await expect(page.getByRole("heading", { level: 1, name: "This link has expired or isn't valid" })).toBeVisible();
    await expect(
      page.getByText("Ask whoever sent it for a new one. On your own server, run the reset-link command again.")
    ).toBeVisible();
    await expect(page.getByRole("link", { name: "Go to sign in" })).toHaveAttribute("href", "/login");
    await expect(page.locator("form")).toHaveCount(0);
  }
});

test("an unreachable server says the link still works", async ({ page }) => {
  const DOWN = "monai couldn't reach its server. Your link still works. Try again in a minute.";
  await page.goto(`/reset/${fake.RESET_DOWN}`);
  await expect(page.getByRole("alert").filter({ hasText: DOWN })).toBeVisible();
  await expect(page.locator("form")).toHaveCount(0);
  await page.goto(`${OK}?e=down`);
  await expect(page.getByRole("alert").filter({ hasText: DOWN })).toBeVisible();
  await expect(newPw(page)).toBeVisible();
});

test("the reset route: origin check, malformed token, too long, spent link, success; never echoes the password", async ({ request, baseURL }) => {
  const origin = new URL(baseURL!).origin;
  const post = (form: Record<string, string>, headers: Record<string, string> = { Origin: origin }) =>
    request.post("/auth/reset", { form, headers, maxRedirects: 0 });
  const p = pw(16);
  expect((await post({ token: fake.RESET_OK, password: p, confirm: p }, { Origin: "https://evil.example" })).status()).toBe(403);
  expect((await post({ token: fake.RESET_OK, password: p, confirm: p }, { Origin: "null", "Sec-Fetch-Site": "cross-site" })).status()).toBe(403);
  const bad = await post({ token: "abc", password: p, confirm: p });
  expect(bad.headers()["location"]).toBe("/login");
  const long = pw(257);
  expect((await post({ token: fake.RESET_OK, password: long, confirm: long })).headers()["location"]).toBe(`${OK}?e=long`);
  const used = await post({ token: fake.RESET_USED, password: p, confirm: p });
  expect(used.headers()["location"]).toBe(`/reset/${fake.RESET_USED}`);
  const down = await post({ token: fake.RESET_DOWN, password: p, confirm: p });
  expect(down.headers()["location"]).toBe(`/reset/${fake.RESET_DOWN}?e=down`);
  const ok = await post({ token: fake.RESET_OK, password: p, confirm: p });
  expect(ok.status()).toBe(303);
  expect(ok.headers()["location"]).toBe("/overview");
  for (const r of [bad, used, down, ok]) expect(r.headersArray().map((h) => h.value).join("\n")).not.toContain(p);
});

test.describe("signed in", () => {
  test.use({
    storageState: {
      cookies: [{ name: "monai_session", value: fake.SESSION_TOKEN, domain: "127.0.0.1", path: "/", expires: -1, httpOnly: true, secure: false, sameSite: "Strict" }],
      origins: [],
    },
  });

  test("a reset link still renders its form", async ({ page }) => {
    await page.goto(OK);
    await expect(page).toHaveURL(new RegExp(`${OK}$`));
    await expect(newPw(page)).toBeVisible();
  });
});

test("at 375px the card fits with no horizontal scroll", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto(OK);
  await expect(newPw(page)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});
