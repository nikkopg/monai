import { test, expect, type Page } from "@playwright/test";

// Overview's way into setup and the "Finish setup" way back (Phase 52, ONB-01/04). Synthetic data only.
type Setup = { step: 1 | 2 | 3 | null; skipped: number[]; deferred: boolean; done: boolean };
const OPEN: Setup = { step: null, skipped: [], deferred: false, done: false };
const LATER: Setup = { ...OPEN, step: 2, deferred: true };
// A route compiles on its first visit under next dev, which can pass the 5 s default.
const COLD = { timeout: 30_000 };

// /api/auth/me has no `setup` key when undefined; a saved patch shows in the next read, as on the server.
async function mockSetup(page: Page, setup?: Setup, status = 200) {
  let current = setup;
  await page.route("**/api/auth/me", (route) =>
    route.fulfill(
      status === 200
        ? { json: { username: "alex", display_name: null, is_admin: false, preferences: {}, ...(current && { setup: current }) } }
        : { status, json: { detail: "synthetic failure" } },
    ),
  );
  await page.route("**/api/me/onboarding", (route) => {
    current = { ...(current ?? OPEN), ...route.request().postDataJSON() };
    return route.fulfill({ json: { setup: current } });
  });
}

const h1 = (page: Page, name: string) => page.getByRole("heading", { level: 1, name });
const entry = (page: Page) => page.getByRole("link", { name: "Finish setup", exact: true });
const cardTitle = (page: Page) => page.getByRole("heading", { level: 2, name: "Finish setting up monai" });
const sidebar = (page: Page) => page.locator(".app-sidebar");
// Time for an answer to act. The fake backend's unread error bodies keep `networkidle` from ever firing.
const settle = (page: Page) => page.waitForTimeout(1000);

test("a new person is sent from Overview to setup, and Back does not loop", async ({ page }) => {
  test.slow(); // three routes to compile under next dev
  await mockSetup(page, OPEN);
  await page.goto("/records");
  await page.goto("/overview");
  await expect(page).toHaveURL(/\/welcome$/, COLD);
  await page.goBack();
  await expect(page).toHaveURL(/\/records$/);
});

test("Records never sends a new person to setup", async ({ page }) => {
  await mockSetup(page, OPEN);
  await page.goto("/records");
  await expect(sidebar(page).getByRole("link", { name: "Finish setup" })).toBeVisible();
  await settle(page);
  await expect(page).toHaveURL(/\/records$/);
});

test("leaving Overview before the answer arrives is not undone", async ({ page }) => {
  await mockSetup(page, OPEN);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/api/auth/me", async (route) => {
    await held;
    await route.fallback();
  });
  await page.goto("/overview");
  await sidebar(page).getByRole("link", { name: "Records" }).click();
  await expect(page).toHaveURL(/\/records$/, COLD);
  release();
  await expect(sidebar(page).getByRole("link", { name: "Finish setup" })).toBeVisible();
  await settle(page);
  await expect(page).toHaveURL(/\/records$/);
});

test("after Skip setup for now, Overview stays and shows the card", async ({ page }) => {
  await mockSetup(page, OPEN);
  await page.goto("/overview");
  await expect(page).toHaveURL(/\/welcome$/, COLD);
  await page.getByRole("button", { name: "Skip setup for now" }).click();
  await expect(cardTitle(page)).toBeVisible(COLD);
  await page.reload();
  await expect(cardTitle(page)).toBeVisible();
  await expect(page).toHaveURL(/\/overview$/);
});

for (const [step, text] of [
  [null, "You stopped at step 1 of 3, your accounts."],
  [2, "You stopped at step 2 of 3, your investments."],
  [3, "You stopped at step 3 of 3, your first chat."],
] as const) {
  test(`put off at step ${step}: the card under the heading says where`, async ({ page }) => {
    await mockSetup(page, { ...LATER, step });
    await page.goto("/overview");
    const card = page.getByTestId("finish-setup-card");
    await expect(card.getByRole("heading", { level: 2, name: "Finish setting up monai" })).toBeVisible();
    await expect(card.getByText(text, { exact: true })).toBeVisible();
    await expect(card.getByRole("link", { name: "Finish setup" })).toHaveAttribute("href", "/welcome");
    await expect(card.getByRole("button")).toHaveCount(0);
    const title = (await h1(page, "Overview").boundingBox())!;
    const box = (await card.boundingBox())!;
    expect(box.y).toBeGreaterThan(title.y);
    // Above everything else, the load error included (the fake backend has no dashboard).
    const error = (await page.getByText("Couldn't load the dashboard.", { exact: false }).first().boundingBox())!;
    expect(box.y + box.height).toBeLessThan(error.y);
  });
}

for (const [name, setup, status] of [
  ["finished setup", { ...OPEN, done: true }, 200],
  ["no setup key", undefined, 200],
  ["a failed /api/auth/me", OPEN, 500],
] as const) {
  test(`${name}: no redirect, no card, no entry`, async ({ page }) => {
    await mockSetup(page, setup, status);
    const answered = page.waitForResponse("**/api/auth/me");
    await page.goto("/overview");
    await answered;
    await settle(page);
    await expect(h1(page, "Overview")).toBeVisible();
    await expect(page).toHaveURL(/\/overview$/);
    await expect(cardTitle(page)).toHaveCount(0);
    await expect(entry(page)).toHaveCount(0);
    await page.setViewportSize({ width: 375, height: 812 });
    await page.getByRole("button", { name: "More" }).click();
    await expect(page.getByRole("menuitem").first()).toHaveText("Settings");
    await expect(page.getByRole("menuitem", { name: "Finish setup" })).toHaveCount(0);
  });
}

test("the sidebar ends with Finish setup, expanded and collapsed", async ({ page }) => {
  await mockSetup(page, LATER);
  await page.goto("/records");
  const link = sidebar(page).getByRole("link", { name: "Finish setup" });
  const last = sidebar(page).locator("nav a").last();
  await expect(link).toHaveAttribute("href", "/welcome");
  await expect(link).toHaveText("Finish setup");
  await expect(last).toHaveText("Finish setup");
  await expect(link).not.toHaveAttribute("aria-current");
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect(link).toHaveAttribute("title", "Finish setup");
  await expect(link).toHaveText("");
  await link.click();
  await expect(page).toHaveURL(/\/welcome$/, COLD);
});

test("on a phone Finish setup is the first More row, above Settings", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await mockSetup(page, LATER);
  await page.goto("/records");
  // The hidden sidebar shows that Nav has its answer before the menu opens.
  await expect(sidebar(page).locator('a[href="/welcome"]')).toHaveCount(1);
  await page.getByRole("button", { name: "More" }).click();
  const first = page.getByRole("menuitem", { name: "Finish setup" });
  await expect(first).toBeFocused();
  await expect(first).toHaveAttribute("href", "/welcome");
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem", { name: "Settings" })).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/welcome$/, COLD);
});

test("finishing setup removes the entry without a reload", async ({ page }) => {
  await mockSetup(page, LATER);
  await page.goto("/records");
  const link = sidebar(page).getByRole("link", { name: "Finish setup" });
  await expect(link).toBeVisible();
  await page.evaluate((detail) => window.dispatchEvent(new CustomEvent("monai:setup", { detail })), { ...LATER, done: true });
  await expect(link).toHaveCount(0);
});
