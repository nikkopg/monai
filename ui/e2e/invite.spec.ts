import { randomBytes } from "node:crypto";

import { test, expect, type Page } from "@playwright/test";

import fake from "./support/fake-auth-backend.cjs";

// The invite page (Phase 51, ADMIN-03). The fake backend decides each state by a
// fixed synthetic token and stays stateless, so INVITE_OK can be redeemed by
// parallel tests. Names and passwords are synthetic or generated per test.
const pw = (n: number) => randomBytes(n).toString("base64url").slice(0, n);
const OK = `/invite/${fake.INVITE_OK}`;
const username = (page: Page) => page.getByLabel("Username");
const display = (page: Page) => page.getByLabel("Display name");
const password = (page: Page) => page.getByLabel("Password", { exact: true });
const confirmPw = (page: Page) => page.getByLabel("Confirm password");

test("a valid invite: fill the four fields, Create account, land signed in", async ({ page, context }) => {
  await page.goto(OK);
  await expect(page.getByRole("heading", { level: 1, name: "Create your account" })).toBeVisible();
  await username(page).fill("zz-sam");
  await display(page).fill("Sam Example");
  const p = pw(16);
  await password(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/welcome$/);
  const cookie = (await context.cookies()).find((c) => c.name === "monai_session");
  expect(cookie?.value).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(cookie?.value).not.toBe(fake.SESSION_TOKEN);
});

test.describe("link hygiene", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test("opens with no session: no login redirect, no referrer, no store, a bare page", async ({ page }) => {
    const res = await page.goto(OK);
    expect(res?.status()).toBe(200);
    await expect(page).toHaveURL(new RegExp(`${OK}$`));
    expect(res?.headers()["referrer-policy"]).toBe("no-referrer");
    expect(res?.headers()["cache-control"]).toContain("no-store");
    await expect(page).toHaveTitle("Create your account · monai");
    await expect(username(page)).toBeVisible();
    await expect(page.getByRole("navigation")).toHaveCount(0);
  });

  test("the relay is open without a cookie", async ({ page, request, baseURL }) => {
    await page.goto(OK);
    const origin = new URL(baseURL!).origin;
    const p = pw(16);
    const post = await request.post("/auth/invite", {
      form: { token: fake.INVITE_OK, username: "zz-sam", password: p, confirm: p },
      headers: { Origin: origin },
      maxRedirects: 0,
    });
    expect(post.status()).toBe(303);
    expect(post.headers()["location"]).toBe("/welcome");
  });
});

test("POST /api/auth/invite and /api/auth/invite/check answer 404 to the browser", async ({ page }) => {
  await page.goto(OK);
  for (const path of ["/api/auth/invite", "/api/auth/invite/check"]) {
    const res = await page.request.post(path, { data: { token: fake.INVITE_OK } });
    expect(res.status()).toBe(404);
  }
});

const DEAD = [
  [fake.INVITE_USED, "This invite was already used", "If that was you, sign in with your username and password. If not, ask the admin for a new invite."],
  [fake.INVITE_EXPIRED, "This invite has expired", "Invites work for 72 hours. Ask the admin for a new one."],
  [randomBytes(32).toString("base64url"), "This invite isn't valid", "The link may be incomplete, or the admin took it back. Ask the admin for a new one."],
] as const;

for (const [token, heading, body] of DEAD) {
  test(`a dead invite says "${heading}", offers sign-in, no form`, async ({ page }) => {
    await page.goto(`/invite/${token}`);
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await expect(page.getByText(body)).toBeVisible();
    await expect(page.getByRole("link", { name: "Go to sign in" })).toHaveAttribute("href", "/login");
    await expect(page.locator("form")).toHaveCount(0);
  });
}

test("an unreachable server says the invite still works", async ({ page }) => {
  const DOWN = "monai couldn't reach its server. Your invite still works. Try again in a minute.";
  await page.goto(`/invite/${fake.INVITE_DOWN}`);
  await expect(page.getByRole("heading", { level: 1, name: "Create your account" })).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: DOWN })).toBeVisible();
  await expect(page.locator("form")).toHaveCount(0);
  await page.goto(`${OK}?e=down`);
  await expect(page.getByRole("alert").filter({ hasText: DOWN })).toBeVisible();
  await expect(username(page)).toBeVisible();
});

const MESSAGES = {
  taken: ["That username is taken. Choose another.", username],
  name: ["Use 3 to 32 letters, numbers, dots, dashes or underscores.", username],
  display: ["Use 64 characters or fewer, with no tabs or line breaks.", display],
  short: ["Use at least 10 characters.", password],
  long: ["Use 256 characters or fewer.", password],
  mismatch: ["The two passwords don't match.", confirmPw],
} as const;

for (const [code, [text, field]] of Object.entries(MESSAGES)) {
  test(`?e=${code} shows its message under the right field and focuses it`, async ({ page }) => {
    await page.goto(`${OK}?e=${code}&u=zz-sam&n=Sam`);
    const f = field(page);
    await expect(f).toHaveAccessibleDescription(new RegExp(text.replace(/\./g, "\\.")));
    await expect(f).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByRole("alert").filter({ hasText: text })).toBeVisible();
    await expect(f).toBeFocused();
    await expect(username(page)).toHaveValue("zz-sam");
    await expect(display(page)).toHaveValue("Sam");
  });
}

test("u and n come back as text, cut to 64 characters", async ({ page }) => {
  await page.goto(`${OK}?e=taken&u=${encodeURIComponent("<b>zz</b>" + "x".repeat(80))}&n=${"y".repeat(80)}`);
  await expect(username(page)).toHaveValue(("<b>zz</b>" + "x".repeat(80)).slice(0, 64));
  await expect(display(page)).toHaveValue("y".repeat(64));
  await expect(page.locator("b", { hasText: /^zz$/ })).toHaveCount(0);
});

test("a taken username comes back with the display name refilled; the URL never holds the password", async ({ page }) => {
  await page.goto(OK);
  await page.waitForLoadState("networkidle");
  await username(page).fill("taken");
  await display(page).fill("Sam Example");
  const p = pw(16);
  await password(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(new RegExp(`${OK}\\?e=taken`));
  expect(page.url()).not.toContain(p);
  await expect(page.getByRole("alert").filter({ hasText: "That username is taken. Choose another." })).toBeVisible();
  await expect(username(page)).toBeFocused();
  await expect(display(page)).toHaveValue("Sam Example");
  await expect(password(page)).toHaveValue("");
});

test("pending: Creating…, aria-disabled, a repeat click submits nothing", async ({ page }) => {
  await page.goto(OK);
  await page.waitForLoadState("networkidle");
  await page.evaluate(() => {
    (window as unknown as { submits: number }).submits = 0;
    window.addEventListener("submit", (e) => {
      if (!e.defaultPrevented) (window as unknown as { submits: number }).submits++;
      e.preventDefault();
    });
  });
  await username(page).fill("zz-sam");
  const p = pw(16);
  await password(page).fill(p);
  await confirmPw(page).fill(p);
  await page.getByRole("button", { name: "Create account" }).click();
  const button = page.getByRole("button", { name: "Creating…" });
  await expect(button).toHaveAttribute("aria-disabled", "true");
  await button.click({ force: true });
  expect(await page.evaluate(() => (window as unknown as { submits: number }).submits)).toBe(1);
});

test("a session cookie shows the replace notice; no cookie does not", async ({ page, context }) => {
  const NOTICE = "This browser is signed in to monai. Creating this account replaces that session.";
  await page.goto(OK);
  await expect(page.getByRole("status").filter({ hasText: NOTICE })).toBeVisible();
  await context.clearCookies();
  await page.goto(OK);
  await expect(page.getByText(NOTICE)).toHaveCount(0);
});

test.describe("with JavaScript off", () => {
  test.use({ javaScriptEnabled: false });

  test("a valid submit creates the account", async ({ page }) => {
    await page.goto(OK);
    await username(page).fill("zz-sam");
    const p = pw(16);
    await password(page).fill(p);
    await confirmPw(page).fill(p);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/welcome$/);
  });

  test("a mismatch comes back under Confirm password", async ({ page }) => {
    await page.goto(OK);
    await username(page).fill("zz-sam");
    await password(page).fill(pw(16));
    await confirmPw(page).fill(pw(16));
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(`${OK}?e=mismatch&u=zz-sam`);
    await expect(confirmPw(page)).toHaveAccessibleDescription(/The two passwords don't match\./);
  });
});
