import { test, expect, type Page, type Request } from "@playwright/test";

// Hide amounts is a per-user server preference (Phase 51, D-17): AppShell reads
// preferences.hide_amounts from /api/auth/me and the eye saves with
// PUT /api/me/preferences. Route-mocked, synthetic figures only.

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });
const TOTAL = "7,654,321"; // pii-ok synthetic

type Opts = { prefs?: Record<string, unknown>; admin?: boolean; meDelayMs?: number; putStatus?: number };

// The Investments page (its hero carries the eye button) with /me and the save mocked.
async function setup(page: Page, o: Opts = {}) {
  const puts: unknown[] = [];
  await page.route("**/api/**", (r) => r.fulfill(json({ detail: "not mocked" }, 404)));
  await page.route("**/api/investments/summary**", (r) =>
    r.fulfill(
      json({
        groups: [],
        asset_type_groups: [],
        total_value: 7654321, // pii-ok synthetic
        total_unrealized_pnl: 123456, // pii-ok synthetic
        total_realized_pnl: 0,
        as_of: "2026-01-02",
      }),
    ),
  );
  await page.route("**/api/investments/history**", (r) => r.fulfill(json({ points: [] })));
  await page.route("**/api/platforms", (r) => r.fulfill(json([])));
  await page.route("**/api/closed-positions**", (r) => r.fulfill(json([])));
  await page.route("**/api/auth/me", async (r) => {
    if (o.meDelayMs) await new Promise((res) => setTimeout(res, o.meDelayMs));
    await r.fulfill(json({ username: "zz-user", display_name: null, is_admin: o.admin ?? true, preferences: o.prefs ?? {} }));
  });
  await page.route("**/api/me/preferences", async (r) => {
    puts.push(r.request().postDataJSON());
    const status = o.putStatus ?? 200;
    await r.fulfill(status === 200 ? json({ preferences: r.request().postDataJSON() }) : json({ detail: "boom" }, status));
  });
  return puts;
}

const attr = (page: Page) => page.evaluate(() => document.documentElement.dataset.hideAmounts ?? null);

test.describe("hide amounts follows the account", () => {
  test("the saved choice from /me hides the figures", async ({ page }) => {
    await setup(page, { prefs: { hide_amounts: true } });
    await page.goto("/investments");
    await expect(page.getByRole("button", { name: "Show amounts" })).toHaveAttribute("aria-pressed", "true");
    expect(await attr(page)).toBe("1");
    expect(await page.locator(".hero-head").first().innerText()).not.toContain(TOTAL);
  });

  test("a saved false shows the figures", async ({ page }) => {
    await setup(page, { prefs: { hide_amounts: false } });
    await page.goto("/investments");
    await expect(page.getByRole("button", { name: "Hide amounts" })).toHaveAttribute("aria-pressed", "false");
    await expect(page.locator(".hero-head").first()).toContainText(TOTAL);
    expect(await attr(page)).toBeNull();
  });

  test("the eye sends one PUT with the new value", async ({ page }) => {
    const puts = await setup(page);
    await page.goto("/investments");
    await page.getByRole("button", { name: "Hide amounts" }).click();
    await expect(page.getByRole("button", { name: "Show amounts" })).toBeVisible();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0]).toEqual({ hide_amounts: true });
    expect(await attr(page)).toBe("1");
  });

  test("unknown counts as hidden until /me answers", async ({ page }) => {
    await setup(page, { prefs: { hide_amounts: false }, meDelayMs: 4000 });
    await page.goto("/investments", { waitUntil: "commit" });
    await expect.poll(() => attr(page), { timeout: 30_000 }).toBe("1");
    await expect.poll(() => attr(page), { timeout: 10_000 }).toBeNull();
  });

  test("a failed /me shows the figures", async ({ page }) => {
    await setup(page);
    await page.route("**/api/auth/me", (r) => r.fulfill(json({ detail: "down" }, 503)));
    await page.goto("/investments");
    await expect.poll(() => attr(page)).toBeNull();
  });

  test("bare pages never ask /me for it", async ({ page }) => {
    const asked: Request[] = [];
    await page.route("**/api/**", (r) => r.fulfill(json({ detail: "not mocked" }, 404)));
    page.on("request", (q) => q.url().includes("/api/auth/me") && asked.push(q));
    await page.context().clearCookies();
    await page.goto("/login");
    await expect(page.locator("form")).toBeVisible();
    expect(asked).toHaveLength(0);
  });
});

const OLD_KEY = "monai.hideAmounts";
const seedOldKey = (page: Page, v: string) =>
  page.addInitScript(([k, val]) => {
    // once: a reload must not bring back a key the app removed
    if (!sessionStorage.getItem("seeded")) {
      sessionStorage.setItem("seeded", "1");
      localStorage.setItem(k, val);
    }
  }, [OLD_KEY, v]);
const oldKey = (page: Page) => page.evaluate((k) => localStorage.getItem(k), OLD_KEY);

test.describe("the one-time move from this browser", () => {
  test("an old local choice is copied once and its key removed", async ({ page }) => {
    const puts = await setup(page);
    await seedOldKey(page, "1");
    await page.goto("/investments");
    await expect(page.getByRole("button", { name: "Show amounts" })).toBeVisible({ timeout: 20_000 }); // cold dev compile
    await expect.poll(() => oldKey(page)).toBeNull();
    expect(puts).toEqual([{ hide_amounts: true }]);
    expect(await attr(page)).toBe("1");
  });

  test("a failed copy leaves the key for the next load", async ({ page }) => {
    const puts = await setup(page, { putStatus: 500 });
    await seedOldKey(page, "1");
    await page.goto("/investments");
    await expect.poll(() => puts.length, { timeout: 20_000 }).toBe(1);
    expect(await oldKey(page)).toBe("1");
    expect(await attr(page)).toBe("1");
  });

  test("a saved server value wins and nothing is sent", async ({ page }) => {
    const puts = await setup(page, { prefs: { hide_amounts: false } });
    await seedOldKey(page, "1");
    await page.goto("/investments");
    await expect(page.getByRole("button", { name: "Hide amounts" })).toBeVisible();
    expect(puts).toHaveLength(0);
    expect(await attr(page)).toBeNull();
  });
});

test.describe("save failures and the Preferences row", () => {
  test("a failed save flips the eye back and says so", async ({ page }) => {
    await setup(page, { putStatus: 500 });
    await page.goto("/investments");
    await page.getByRole("button", { name: "Hide amounts" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Couldn't save the hide amounts setting." })).toHaveCount(1);
    await expect(page.getByRole("button", { name: "Hide amounts" })).toHaveAttribute("aria-pressed", "false");
    expect(await attr(page)).toBeNull();
  });

  test("a non-admin sees the row, and checking it saves at once", async ({ page }) => {
    const puts = await setup(page, { admin: false });
    await page.goto("/settings");
    const box = page.getByLabel("Hide amounts on screen");
    await expect(box).not.toBeChecked();
    await expect(page.getByText("Shows dots instead of the amounts on the Overview and Investments cards. Saved to your account, so it applies on every device you sign in on.")).toBeVisible();
    await box.check();
    await expect(page.getByText("Saved.")).toBeVisible();
    expect(puts).toEqual([{ hide_amounts: true }]);
    await expect(box).toBeChecked();
    expect(await page.getByRole("button", { name: "Save Preferences" }).count()).toBe(0);
  });

  test("a failed save unchecks the box and shows the failure line", async ({ page }) => {
    await setup(page, { admin: false, putStatus: 500 });
    await page.goto("/settings");
    const box = page.getByLabel("Hide amounts on screen");
    await box.click(); // not check(): the box flips back, which check() reports as an error
    await expect(page.getByText("Save failed: boom. Your previous settings are unchanged. Try again.")).toBeVisible();
    await expect(box).not.toBeChecked();
  });

  test("for the admin the row comes before the server fields", async ({ page }) => {
    await setup(page, { admin: true });
    await page.goto("/settings");
    const row = page.getByLabel("Hide amounts on screen");
    const currency = page.getByLabel("Base currency");
    await expect(currency).toBeVisible();
    const [a, b] = [await row.boundingBox(), await currency.boundingBox()];
    expect(a!.y).toBeLessThan(b!.y);
  });
});
