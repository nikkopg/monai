import { test, expect, type Page } from "@playwright/test";

import { ERROR_COPY } from "../app/chat/errors";
import { mockStreams, queryBodies, type StreamScript } from "./stream-mock";

// The setup walkthrough's frame (Phase 52, ONB-01/04). Synthetic data only.
type Setup = { step: 1 | 2 | 3 | null; skipped: number[]; deferred: boolean; done: boolean };
const OPEN: Setup = { step: null, skipped: [], deferred: false, done: false };
// Overview compiles on its first visit under next dev, which can pass the 5 s default.
const COLD = { timeout: 30_000 };

// Mocks /api/auth/me (no `setup` key when undefined) and records every PUT of the setup state.
async function mockSetup(page: Page, setup?: Setup, putStatus = 200, username = "alex") {
  const puts: unknown[] = [];
  let current = setup;
  await page.route("**/api/auth/me", (route) =>
    route.fulfill({ json: { username, display_name: null, is_admin: false, preferences: {}, ...(current && { setup: current }) } }),
  );
  await page.route("**/api/me/onboarding", async (route) => {
    const body = route.request().postDataJSON();
    puts.push(body);
    if (putStatus === 200) current = { ...(current ?? OPEN), ...body };
    await route.fulfill(
      putStatus === 200
        ? { json: { setup: current } }
        : { status: putStatus, json: { detail: "synthetic failure" } },
    );
  });
  return puts;
}

const heading = (page: Page, name: string) => page.getByRole("heading", { level: 1, name });
const skip = (page: Page) => page.getByRole("button", { name: "Skip setup for now" });

test("step 1 has no sidebar; Skip setup for now is stored, then opens Overview", async ({ page }) => {
  const puts = await mockSetup(page, OPEN);
  await page.goto("/welcome");
  await expect(heading(page, "Add your accounts")).toBeVisible();
  await expect(page.getByText("Step 1 of 3")).toBeVisible();
  await expect(page).toHaveTitle("Set up monai · monai");
  await expect(page.getByRole("navigation")).toHaveCount(0);
  await skip(page).click();
  await expect(page).toHaveURL(/\/overview$/, COLD);
  expect(puts).toEqual([{ deferred: true }]);
});

test("a refused skip stays, says why and offers Records", async ({ page }) => {
  await mockSetup(page, OPEN, 500);
  await page.goto("/welcome");
  await skip(page).click();
  await expect(page.getByRole("alert").filter({ hasText: "Couldn't save that: synthetic failure. Overview will keep opening setup until it's saved." })).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Records instead" })).toHaveAttribute("href", "/records");
  await expect(skip(page)).toBeEnabled();
  await expect(page).toHaveURL(/\/welcome$/);
});

test("a skip that never reaches the server says so", async ({ page }) => {
  await mockSetup(page, OPEN);
  await page.route("**/api/me/onboarding", (route) => route.abort());
  await page.goto("/welcome");
  await skip(page).click();
  await expect(page.getByRole("alert").filter({ hasText: "Couldn't save that: monai can't be reached." })).toBeVisible();
});

test("shows the skeleton, then the saved step, never step 1 first", async ({ page }) => {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await mockSetup(page, { ...OPEN, step: 2 });
  await page.route("**/api/auth/me", async (route) => {
    await held;
    await route.fallback();
  });
  await page.goto("/welcome");
  await expect(page.getByRole("status", { name: "Loading setup" })).toBeVisible();
  await expect(page.getByText("monai", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(0);
  release();
  await expect(heading(page, "Add your investments")).toBeVisible();
  await expect(page.getByText("Step 2 of 3")).toBeVisible();
});

test("?step= wins over the saved step", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 2 });
  await page.goto("/welcome?step=3");
  await expect(page.getByText("Step 3 of 3")).toBeVisible();
});

test("no setup key shows step 1", async ({ page }) => {
  await mockSetup(page);
  await page.goto("/welcome");
  await expect(heading(page, "Add your accounts")).toBeVisible();
  await expect(page).toHaveURL(/\/welcome$/);
});

test("finished setup leaves for Overview", async ({ page }) => {
  await mockSetup(page, { ...OPEN, done: true });
  await page.goto("/welcome");
  await expect(page).toHaveURL(/\/overview$/, COLD);
});

test("an ended session goes to sign-in and remembers /welcome", async ({ page }) => {
  await page.route("**/api/auth/me", (route) => route.fulfill({ status: 401, json: { detail: "Invalid or expired session" } }));
  await page.goto("/welcome");
  await expect(page).toHaveURL(/\/login\?expired=1&next=%2Fwelcome$/);
});

type Account = {
  id: number; name: string; type: string; currency: string;
  is_owner?: boolean; owner_username?: string; member_usernames?: string[];
};

// GET and POST /api/accounts plus GET /api/net-worth over one in-memory list; returns the posted bodies.
async function mockAccounts(page: Page, accounts: Account[] = [], balances: Record<number, number> = {}) {
  const posts: Record<string, unknown>[] = [];
  await page.route("**/api/accounts", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: accounts });
    const body = route.request().postDataJSON();
    posts.push(body);
    const added = { id: 100 + posts.length, name: body.name, type: body.type, currency: body.currency, is_owner: true, member_usernames: [] };
    accounts.push(added);
    balances[added.id] = body.opening_balance ?? 0;
    await route.fulfill({ status: 201, json: added });
  });
  await page.route("**/api/net-worth", (route) =>
    route.fulfill({ json: { liquid_accounts: accounts.map((a) => ({ id: a.id, native_balance: balances[a.id] ?? 0 })), investment_groups: [] } }),
  );
  return posts;
}

const nameField = (page: Page) => page.getByLabel("Name", { exact: true });
const addAccount = (page: Page) => page.getByRole("button", { name: "Add account", exact: true });
const rows = (page: Page) => page.getByRole("listitem");

test("one press adds an account with today's balance and lists it", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  await page.goto("/welcome");
  await nameField(page).fill("  Savings  ");
  await page.getByLabel("Balance today (IDR)").fill("1500000");
  await addAccount(page).click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText("Savings");
  await expect(rows(page)).toContainText("1,500,000");
  await expect(page.getByRole("status").filter({ hasText: "Savings was added." })).toBeVisible();
  expect(posts).toEqual([{ name: "Savings", type: "liquid", currency: "IDR", opening_balance: 1500000 }]);
  await expect(nameField(page)).toHaveValue("");
  await expect(nameField(page)).toBeFocused();
  await expect(page.getByLabel("Balance today (IDR)")).toHaveValue("");
});

test("an empty balance posts no opening_balance", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  await page.goto("/welcome");
  await nameField(page).fill("Savings");
  await addAccount(page).click();
  await expect(rows(page)).toHaveCount(1);
  expect(posts).toEqual([{ name: "Savings", type: "liquid", currency: "IDR" }]);
});

const own = (id: number, name: string, more: Partial<Account> = {}): Account =>
  ({ id, name, type: "liquid", currency: "IDR", is_owner: true, member_usernames: [], ...more });
const sharedByAlex: Account = own(2, "Savings", { is_owner: false, owner_username: "alex", member_usernames: ["riley"] });
const FIX_IT = "Something wrong? Rename an account or adjust its balance from its menu in Settings. To change its currency or remove it, delete its Adjustment in Records first, then delete the account in Settings. Then choose Finish setup in the menu to come back.";
const SHARED_NOTE = "Accounts shared with you are already here. You don't need to add them again.";
const UNREACHABLE = "monai can't be reached. Check your connection, then try again. The same account can't be added twice.";
const alertWith = (page: Page, text: string) => page.getByRole("alert").filter({ hasText: text });

// Holds every matching request until release() is called.
async function hold(page: Page, url: string, method = "GET") {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(url, async (route) => {
    if (route.request().method() === method) await held;
    await route.fallback();
  });
  return () => release();
}

test("shared accounts come first and say whose they are", async ({ page }) => {
  await mockSetup(page, OPEN, 200, "riley");
  await mockAccounts(
    page,
    [own(1, "Cash", { currency: "USD", member_usernames: ["sam"] }), sharedByAlex, own(3, "Broker cash", { type: "investment" })],
    { 1: 250.75, 2: 900000 },
  );
  await page.goto("/welcome");
  await expect(rows(page)).toHaveCount(2);
  await expect(rows(page).nth(0)).toContainText("Savings");
  await expect(rows(page).nth(0).getByText("Shared with you", { exact: true })).toBeVisible();
  await expect(rows(page).nth(0).getByText("Owned by alex", { exact: true })).toBeVisible();
  await expect(rows(page).nth(0)).toContainText("900,000");
  await expect(rows(page).nth(1).getByText("Shared with sam", { exact: true })).toBeVisible();
  await expect(rows(page).nth(1)).toContainText("250.75 USD");
  await expect(page.getByText(SHARED_NOTE)).toBeVisible();
  await expect(page.getByText(FIX_IT)).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings#accounts");
  await expect(page.getByRole("link", { name: "Records", exact: true })).toHaveAttribute("href", "/records");
});

test("a shared account alone shows no fix-it lines", async ({ page }) => {
  await mockSetup(page, OPEN, 200, "riley");
  await mockAccounts(page, [sharedByAlex]);
  await page.goto("/welcome");
  await expect(rows(page)).toHaveCount(1);
  await expect(page.getByText(SHARED_NOTE)).toBeVisible();
  await expect(page.getByText(FIX_IT)).toHaveCount(0);
});

test("no account says so, with one status line and no shared note", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockAccounts(page);
  await page.goto("/welcome");
  await expect(page.getByText("No accounts yet. Add your first one below.")).toBeVisible();
  await expect(page.getByText(SHARED_NOTE)).toHaveCount(0);
  await expect(page.getByText(FIX_IT)).toHaveCount(0);
  await expect(page.getByRole("status")).toHaveCount(1);
});

test("the form works before the list answers, and rows show before balances", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page, [own(1, "Cash")], { 1: 5000 });
  const releaseList = await hold(page, "**/api/accounts");
  const releaseBalances = await hold(page, "**/api/net-worth");
  await page.goto("/welcome");
  await expect(page.getByRole("status", { name: "Loading accounts" })).toBeVisible();
  await nameField(page).fill("Savings");
  await addAccount(page).click();
  await expect.poll(() => posts.length).toBe(1);
  releaseList();
  await expect(rows(page)).toHaveCount(2);
  await expect(rows(page).nth(0)).not.toContainText("5,000");
  releaseBalances();
  await expect(rows(page).nth(0)).toContainText("5,000");
});

test("a list that won't load offers Try again, and the form still adds", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  let fail = true;
  let gets = 0;
  await page.route("**/api/accounts", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    gets += 1;
    return fail ? route.fulfill({ status: 500, json: { detail: "synthetic failure" } }) : route.fallback();
  });
  await page.goto("/welcome");
  await expect(alertWith(page, "Couldn't load your accounts: synthetic failure.")).toBeVisible();
  await expect(page.getByText("No accounts yet.")).toHaveCount(0);
  const before = gets;
  await nameField(page).fill("Savings");
  await addAccount(page).click();
  // The read after the add fails too; only then does the server come back.
  await expect.poll(() => gets).toBeGreaterThan(before);
  await expect(alertWith(page, "Couldn't load your accounts")).toBeVisible();
  expect(posts).toHaveLength(1);
  fail = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(rows(page)).toHaveCount(1);
  await expect(alertWith(page, "Couldn't load your accounts")).toHaveCount(0);
});

test("a balance that won't load shows a dash that says why", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockAccounts(page, [own(1, "Cash")]);
  await page.route("**/api/net-worth", (route) => route.fulfill({ status: 500, json: { detail: "synthetic failure" } }));
  await page.goto("/welcome");
  await expect(rows(page).getByTitle("Balance not available right now")).toHaveText("–");
});

test("the balance label follows the currency and the echo repeats the typed value", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  await page.goto("/welcome");
  await expect(page.getByText("Leave it empty to start at zero. Use a minus sign for money you owe, such as a credit card.")).toBeVisible();
  await expect(page.getByText(/^Saves as/)).toHaveCount(0);
  await nameField(page).fill("Savings");
  await page.getByLabel("Balance today (IDR)").fill("1500000");
  await expect(page.getByText("Saves as Rp 1,500,000", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Balance today (IDR)")).toHaveAccessibleDescription(/money you owe.*Saves as Rp 1,500,000/);
  await page.getByLabel("Currency").selectOption("USD");
  await page.getByLabel("Balance today (USD)").fill("1500");
  await expect(page.getByText("Saves as 1,500.00 USD", { exact: true })).toBeVisible();
  await page.getByLabel("Currency").selectOption("IDR");
  await page.getByLabel("Balance today (IDR)").fill("1.5");
  await expect(page.getByText(/^Saves as/)).toHaveCount(0);
  await addAccount(page).click();
  await page.getByLabel("Balance today (IDR)").fill("");
  await addAccount(page).click();
  await expect(rows(page)).toHaveCount(1);
  // Only the second press posted: the browser refused 1.5 rupiah.
  expect(posts).toEqual([{ name: "Savings", type: "liquid", currency: "IDR" }]);
});

test("a dollar account is posted in dollars", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  await page.goto("/welcome");
  await nameField(page).fill("Dollars");
  await page.getByLabel("Currency").selectOption("USD");
  await page.getByLabel("Balance today (USD)").fill("250.75");
  await addAccount(page).click();
  await expect(rows(page)).toHaveCount(1);
  expect(posts).toEqual([{ name: "Dollars", type: "liquid", currency: "USD", opening_balance: 250.75 }]);
});

test("a name of spaces is asked for, and nothing is posted", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  await page.goto("/welcome");
  await nameField(page).fill("   ");
  await addAccount(page).click();
  await expect(alertWith(page, "Enter a name for the account.")).toBeVisible();
  await expect(nameField(page)).toHaveAccessibleDescription("Enter a name for the account.");
  expect(posts).toEqual([]);
});

for (const [what, reply, message] of [
  ["a refusal", { status: 422, json: { detail: "An account named 'Savings' already exists" } },
    "Couldn't add the account: An account named 'Savings' already exists. Nothing was changed."],
  ["a dropped connection", null, UNREACHABLE],
  ["a proxy that can't reach the backend", { status: 502, json: { detail: "backend unreachable" } }, UNREACHABLE],
] as const) {
  test(`${what} keeps the typed values and reads the list again`, async ({ page }) => {
    await mockSetup(page, OPEN);
    await mockAccounts(page);
    let gets = 0;
    await page.route("**/api/accounts", (route) => {
      if (route.request().method() === "GET") {
        gets += 1;
        return route.fallback();
      }
      return reply ? route.fulfill(reply) : route.abort();
    });
    await page.goto("/welcome");
    await expect(page.getByText("No accounts yet.", { exact: false })).toBeVisible();
    const before = gets;
    await nameField(page).fill("Savings");
    await page.getByLabel("Balance today (IDR)").fill("5000");
    await addAccount(page).click();
    await expect(alertWith(page, message)).toBeVisible();
    await expect(nameField(page)).toHaveValue("Savings");
    await expect(page.getByLabel("Balance today (IDR)")).toHaveValue("5000");
    await expect(addAccount(page)).toBeEnabled();
    await expect.poll(() => gets).toBeGreaterThan(before);
  });
}

test("a double press sends one request and holds the frame's buttons", async ({ page }) => {
  await mockSetup(page, OPEN);
  const posts = await mockAccounts(page);
  const release = await hold(page, "**/api/accounts", "POST");
  await page.goto("/welcome");
  await nameField(page).fill("Savings");
  await addAccount(page).dblclick();
  await expect(page.getByRole("button", { name: "Adding…" })).toBeDisabled();
  await expect(skip(page)).toBeDisabled();
  await expect(forward(page, "Skip this step")).toBeDisabled();
  release();
  await expect(rows(page)).toHaveCount(1);
  await expect(skip(page)).toBeEnabled();
  expect(posts).toHaveLength(1);
});

for (const width of [1280, 375]) {
  test(`24px between the last card and the footer at ${width} wide`, async ({ page }) => {
    await page.setViewportSize({ width, height: 812 });
    await mockSetup(page, OPEN);
    await mockAccounts(page, [own(1, "Cash")]);
    await page.goto("/welcome");
    await expect(rows(page)).toHaveCount(1);
    const card = (await page.locator("section").last().boundingBox())!;
    const footerTop = await page.getByTestId("setup-footer").evaluate((el) => el.getBoundingClientRect().top);
    expect(Math.round(footerTop - (card.y + card.height))).toBe(24);
  });
}

const forward = (page: Page, name: string) => page.getByRole("button", { name, exact: true });
const PLACE_LOST = "Couldn't save your place. If you leave now, setup may reopen at an earlier step.";
const NOT_ADDED = "This account isn't added yet. Choose Add account, or clear the name and balance to go on.";

test("with nothing of your own, Skip this step records the skip, and browser Back returns", async ({ page }) => {
  const puts = await mockSetup(page, OPEN, 200, "riley");
  await mockAccounts(page, [sharedByAlex]);
  await page.goto("/welcome");
  await expect(rows(page)).toHaveCount(1);
  await expect(forward(page, "Continue")).toHaveCount(0);
  await expect(forward(page, "Back")).toHaveCount(0);
  expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("BODY");
  await forward(page, "Skip this step").click();
  await expect(page).toHaveURL(/\/welcome\?step=2$/);
  await expect(heading(page, "Add your investments")).toBeFocused();
  await page.goBack();
  await expect(heading(page, "Add your accounts")).toBeFocused();
  await expect.poll(() => puts).toEqual([{ step: 2, skipped: [1] }, { step: 1 }]);
});

test("with your own account, Continue takes step 1 out of skipped and scrolls to the top", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 250 });
  const puts = await mockSetup(page, { ...OPEN, step: 1, skipped: [1, 2] });
  await mockAccounts(page, [own(1, "Cash")]);
  await page.goto("/welcome");
  await forward(page, "Continue").click();
  await expect(heading(page, "Add your investments")).toBeFocused();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  expect(puts).toEqual([{ step: 2, skipped: [2] }]);
});

test("steps 2 and 3 have Back, and step 3 has no way forward", async ({ page }) => {
  const puts = await mockSetup(page, { ...OPEN, step: 2, skipped: [1] });
  await page.goto("/welcome");
  await expect(forward(page, "Back")).toBeVisible();
  expect(puts).toEqual([]);
  await forward(page, "Skip this step").click();
  await expect(page).toHaveURL(/\/welcome\?step=3$/);
  await expect(forward(page, "Back")).toBeVisible();
  await expect(forward(page, "Skip this step")).toHaveCount(0);
  await expect(forward(page, "Continue")).toHaveCount(0);
  await forward(page, "Back").click();
  await expect(page).toHaveURL(/\/welcome\?step=2$/);
  await expect.poll(() => puts).toEqual([{ step: 3, skipped: [1, 2] }, { step: 2 }]);
});

test("a typed URL saves the step alone", async ({ page }) => {
  const puts = await mockSetup(page, { ...OPEN, step: 2 });
  await page.goto("/welcome?step=3");
  await expect.poll(() => puts).toEqual([{ step: 3 }]);
});

for (const [what, label, typed, button, accounts] of [
  ["a name", "Name", "Savings", "Continue", [own(1, "Cash")]],
  ["a balance", "Balance today (IDR)", "5000", "Skip this step", []],
  ["an unreadable balance", "Balance today (IDR)", "1.2.3", "Skip this step", []],
] as const) {
  test(`${what} typed but not added stops ${button}`, async ({ page }) => {
    const puts = await mockSetup(page, OPEN);
    await mockAccounts(page, [...accounts]);
    await page.goto("/welcome");
    await expect(rows(page)).toHaveCount(accounts.length);
    await page.getByLabel(label, { exact: true }).pressSequentially(typed);
    await forward(page, button).click();
    await expect(alertWith(page, NOT_ADDED)).toBeVisible();
    await expect(addAccount(page)).toBeFocused();
    await expect(page).toHaveURL(/\/welcome$/);
    expect(puts).toEqual([]);
    await page.getByLabel(label, { exact: true }).fill("");
    await expect(alertWith(page, NOT_ADDED)).toHaveCount(0);
    await forward(page, button).click();
    await expect(page).toHaveURL(/\/welcome\?step=2$/);
  });
}

test("Skip setup for now does not stop at a typed name", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockAccounts(page);
  await page.goto("/welcome");
  await nameField(page).fill("Savings");
  await skip(page).click();
  await expect(page).toHaveURL(/\/overview$/, COLD);
});

test("a step that can't be saved still opens, and says so", async ({ page }) => {
  await mockSetup(page, OPEN, 500);
  await mockAccounts(page);
  await page.goto("/welcome");
  await forward(page, "Skip this step").click();
  await expect(heading(page, "Add your investments")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: PLACE_LOST })).toBeVisible();
});

test("a skip stopped at the proxy says monai can't be reached", async ({ page }) => {
  await mockSetup(page, OPEN, 502);
  await page.goto("/welcome");
  await skip(page).click();
  await expect(alertWith(page, "Couldn't save that: monai can't be reached.")).toBeVisible();
});

// Step 2 (52-04): platforms, then what is held there.
type Platform = { id: number; name: string; kind: string | null; currency: string };
type Held = { id: number; ticker: string; currency: string; asset_type: string; quantity: string; avg_cost: string };

// GET and POST /api/platforms, POST /api/holdings and GET /api/net-worth over one in-memory list.
// The server keeps a dollar cost in rupiah (rate 10,000 here) and may send money as strings.
async function mockInvesting(page: Page, platforms: Platform[] = [], held: Record<number, Held[]> = {}) {
  const sent = { platforms: [] as Record<string, unknown>[], holdings: [] as Record<string, unknown>[], netWorthGets: 0 };
  await page.route("**/api/platforms", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: platforms });
    const body = route.request().postDataJSON();
    sent.platforms.push(body);
    const added = { id: platforms.length + 1, name: body.name, kind: body.kind, currency: body.currency };
    platforms.push(added);
    await route.fulfill({ status: 201, json: added });
  });
  await page.route("**/api/holdings", async (route) => {
    const body = route.request().postDataJSON();
    sent.holdings.push(body);
    const usd = body.currency === "USD";
    (held[body.platform_id] ??= []).push({
      id: 100 + sent.holdings.length, ticker: body.ticker, currency: body.currency, asset_type: body.asset_type,
      quantity: String(body.quantity), avg_cost: String(body.avg_cost * (usd ? 10000 : 1)),
    });
    await route.fulfill({ status: 201, json: { id: 100 + sent.holdings.length } });
  });
  await page.route("**/api/net-worth", async (route) => {
    sent.netWorthGets += 1;
    await route.fulfill({
      json: {
        liquid_accounts: [],
        investment_groups: platforms
          .filter((p) => held[p.id]?.length)
          .map((p) => ({ platform_id: p.id, platform_name: p.name, holdings: held[p.id] })),
      },
    });
  });
  return sent;
}

const brokerA: Platform = { id: 1, name: "Broker A", kind: "brokerage", currency: "IDR" };
const addHolding = (page: Page) => page.getByRole("button", { name: "Add holding", exact: true });
const holdingDialog = (page: Page) => page.getByRole("dialog", { name: "Add holding" });
// A field of the dialog by its visible label: the control is the label's next sibling.
const field = (dialog: ReturnType<typeof holdingDialog>, label: string, tag = "input") =>
  dialog.locator(`label:text-is("${label}") + ${tag}`);

test("step 2: add a platform and one dollar holding, and see it listed under the platform", async ({ page }) => {
  const paths: string[] = [];
  page.on("request", (r) => paths.push(new URL(r.url()).pathname));
  await mockSetup(page, { ...OPEN, step: 2 });
  const sent = await mockInvesting(page);
  await page.goto("/welcome");
  await expect(forward(page, "Skip this step")).toBeVisible();
  await page.getByRole("button", { name: "Add platform", exact: true }).click();
  await page.getByPlaceholder("Platform name").fill("Broker A");
  await page.locator("form").getByRole("button", { name: "Add platform", exact: true }).click();
  await expect(forward(page, "Continue")).toBeVisible();

  await addHolding(page).click();
  const dialog = holdingDialog(page);
  await expect(dialog.getByText("Enter what you hold today. Your account balances stay the same.")).toBeVisible();
  await expect(dialog.getByText("bypassing the event ledger")).toHaveCount(0);
  await field(dialog, "Currency", "select").selectOption("USD");
  await field(dialog, "Ticker").fill("ABC");
  await field(dialog, "Asset type", "select").selectOption("other");
  await field(dialog, "Quantity").fill("10");
  await field(dialog, "Avg cost (USD)").fill("5");
  const gets = sent.netWorthGets;
  await dialog.getByRole("button", { name: "Add holding", exact: true }).click();

  await expect(page.getByRole("status").filter({ hasText: "Holding added." })).toBeVisible();
  await expect(dialog).toHaveCount(0);
  await expect.poll(() => sent.netWorthGets).toBeGreaterThan(gets);
  await expect(addHolding(page)).toBeFocused();
  expect(sent.holdings).toEqual([
    { ticker: "ABC", quantity: 10, avg_cost: 5, currency: "USD", asset_type: "other", platform_id: 1, coingecko_id: null },
  ]);
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText("10 units · average cost 50,000 IDR, converted from dollars");
  await expect(rows(page).getByText("USD", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Broker A" })).toHaveAttribute("href", "/investments/1");
  expect(paths.filter((p) => p === "/api/investments/summary" || /^\/api\/platforms\/\d+\/detail$/.test(p))).toEqual([]);
});

test("step 3 fetches the prices Overview needs and never waits for them", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockAccounts(page, [own(1, "Savings")]);
  let asked = 0;
  await page.route("**/api/investments/summary", () => { asked++; }); // never answers
  await page.goto("/welcome");
  await expect(page.getByRole("button", { name: "Finish", exact: true })).toBeEnabled();
  await expect.poll(() => asked).toBeGreaterThan(0);
});

// The holding dialog (52-04 Task 2): help, A1, A3, A4.
const brokerUsd: Platform = { id: 2, name: "Broker B", kind: null, currency: "USD" };
const NEEDS_RUPIAH = "A bond needs a rupiah account for its coupons, and you don't have one yet. Add one first, then add the bond.";
const COST_HELP = "What you paid for one unit, on average. Your app usually calls it average price or average cost.";
const BOND_COST_HELP =
  "The price for each rupiah of nominal. Leave it at 1 if you paid face value; a bond bought at 101% costs 1.01. Use at most two decimals.";
const COIN_HELP =
  "monai knows BTC, ETH, SOL, USDT, USDC, BNB, XRP, ADA, DOGE and MATIC. Any other coin needs its id, or it isn't counted in your net worth. The id is shown as API ID on the coin's page at coingecko.com, for example bittensor.";
const LOTS_HELP = "Count shares, not lots (1 lot is 100 shares). Stocks here means Indonesian stocks; for any other, choose Other.";
const UNPRICED_HELP = "monai can't look up this price. Set it from the holding's menu on Investments. Until then it isn't counted in your net worth.";

async function openHolding(page: Page, platforms: Platform[] = [{ ...brokerA }], accounts: Account[] | null = null) {
  await mockSetup(page, { ...OPEN, step: 2 });
  const sent = await mockInvesting(page, platforms);
  if (accounts) await page.route("**/api/accounts", (r) => r.fulfill({ json: accounts }));
  await page.goto("/welcome");
  await addHolding(page).click();
  const dialog = holdingDialog(page);
  await expect(dialog).toBeVisible();
  return { sent, dialog };
}

test("A1: a cost the person did not type never outlives Bond (SBN)", async ({ page }) => {
  const { dialog } = await openHolding(page, undefined, [own(1, "Cash")]);
  const type = field(dialog, "Asset type", "select");
  const cost = field(dialog, "Avg cost (IDR)");
  await type.selectOption("bond");
  await expect(cost).toHaveValue("1");
  await type.selectOption("other");
  await expect(cost).toHaveValue("");
  await expect(cost).toHaveAttribute("required", "");
  await type.selectOption("bond");
  await cost.fill("2");
  await type.selectOption("other");
  await expect(cost).toHaveValue("2");
  await cost.fill("7");
  await type.selectOption("bond");
  await expect(cost).toHaveValue("7");
  await type.selectOption("other");
  await expect(cost).toHaveValue("7");
});

test("Bond (SBN) is rupiah, and leaving it gives the choice back", async ({ page }) => {
  const { dialog } = await openHolding(page, undefined, [own(1, "Cash")]);
  const ccy = field(dialog, "Currency", "select");
  await ccy.selectOption("USD");
  await field(dialog, "Asset type", "select").selectOption("bond");
  await expect(ccy).toHaveValue("IDR");
  await expect(ccy).toBeDisabled();
  await expect(field(dialog, "Avg cost (IDR)")).toBeVisible();
  await field(dialog, "Asset type", "select").selectOption("other");
  await expect(ccy).toBeEnabled();
  await expect(ccy).toHaveValue("USD");
});

test("the currency follows the platform until the person picks one", async ({ page }) => {
  const { dialog } = await openHolding(page, [{ ...brokerUsd, id: 1 }, { ...brokerA, id: 2 }]);
  const ccy = field(dialog, "Currency", "select");
  const platform = field(dialog, "Platform", "select");
  await expect(ccy).toHaveValue("USD");
  await platform.selectOption("2");
  await expect(ccy).toHaveValue("IDR");
  await ccy.selectOption("USD");
  await platform.selectOption("1");
  await platform.selectOption("2");
  await expect(ccy).toHaveValue("USD");
});

for (const [what, reply, shown] of [
  ["no rupiah account", { json: [own(1, "Cash", { currency: "USD" })] }, 1],
  ["a rupiah account", { json: [own(1, "Cash")] }, 0],
  ["a list that fails", { status: 500, json: { detail: "synthetic failure" } }, 0],
] as const) {
  test(`A3: with ${what}, the bond message shows ${shown ? "once the list has answered" : "never"}`, async ({ page }) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    const { dialog } = await openHolding(page);
    await page.route("**/api/accounts", async (r) => {
      await held;
      await r.fulfill(reply);
    });
    await field(dialog, "Asset type", "select").selectOption("bond");
    await expect(dialog.getByLabel("Coupons go to")).toBeVisible();
    await expect(dialog.getByText(NEEDS_RUPIAH)).toHaveCount(0);
    const answered = page.waitForResponse("**/api/accounts");
    release();
    await (await answered).finished();
    await expect(dialog.getByText(NEEDS_RUPIAH)).toHaveCount(shown);
    await expect(dialog.getByRole("button", { name: "Add holding", exact: true })).toBeDisabled();
  });
}

test("help lines say what to type, and the total repeats only typed numbers", async ({ page }) => {
  const { dialog } = await openHolding(page, undefined, [own(1, "Cash")]);
  const type = dialog.getByLabel("Asset type", { exact: true });
  const qty = dialog.getByLabel("Quantity", { exact: true });
  await expect(dialog.getByText(COST_HELP)).toBeVisible();
  await expect(dialog.getByText(/^Total cost/)).toHaveCount(0);
  await type.selectOption("idx_stock");
  await expect(qty).toHaveAccessibleDescription(LOTS_HELP);
  await expect(dialog.getByText(UNPRICED_HELP)).toHaveCount(0);
  for (const unpriced of ["mutual_fund", "other"]) {
    await type.selectOption(unpriced);
    await expect(type).toHaveAccessibleDescription(UNPRICED_HELP);
    await expect(dialog.getByText(LOTS_HELP)).toHaveCount(0);
  }
  await qty.fill("10");
  await dialog.getByLabel("Avg cost (IDR)").fill("8000");
  await expect(dialog.getByText("Total cost: Rp 80,000", { exact: true })).toBeVisible();
  await dialog.getByLabel("Currency", { exact: true }).selectOption("USD");
  await dialog.getByLabel("Avg cost (USD)").fill("5");
  await expect(dialog.getByText("Total cost: 50.00 USD", { exact: true })).toBeVisible();
  await expect(dialog.getByLabel("Avg cost (USD)")).toHaveAccessibleDescription(`${COST_HELP} Total cost: 50.00 USD`);
});

test("a bond's cost is per rupiah of nominal, and its total shows a cost per unit by mistake", async ({ page }) => {
  const { dialog } = await openHolding(page, undefined, [own(1, "Cash")]);
  await dialog.getByLabel("Asset type", { exact: true }).selectOption("bond");
  await expect(dialog.getByText(COST_HELP)).toHaveCount(0);
  await dialog.getByLabel("Nominal (IDR)").fill("1000");
  const cost = dialog.getByLabel("Avg cost (IDR)");
  await expect(cost).toHaveAccessibleDescription(`${BOND_COST_HELP} Total cost: Rp 1,000`);
  await cost.fill("1000");
  await expect(dialog.getByText("Total cost: Rp 1,000,000", { exact: true })).toBeVisible();
  // Stored to two decimals: more would be rounded without a word.
  await cost.fill("1.0025");
  await cost.blur(); // React then writes the value attribute, which steps count from without a min
  expect(await cost.evaluate((el: HTMLInputElement) => el.validity.stepMismatch)).toBe(true);
  await cost.fill("1.01");
  await cost.blur();
  expect(await cost.evaluate((el: HTMLInputElement) => el.validity.valid)).toBe(true);
});

test("Crypto says which coins need an id", async ({ page }) => {
  const { dialog } = await openHolding(page);
  await dialog.getByLabel("Asset type", { exact: true }).selectOption("crypto");
  await expect(dialog.getByLabel("CoinGecko id (optional)")).toHaveAccessibleDescription(COIN_HELP);
});

test("A4: every field has its label, and a refusal is an alert that keeps what was typed", async ({ page }) => {
  const { dialog } = await openHolding(page);
  await page.route("**/api/holdings", (r) =>
    r.fulfill({ status: 422, json: { detail: "'ABC' already exists on that platform" } }),
  );
  for (const name of ["Ticker", "Asset type", "Platform", "Quantity", "Avg cost (IDR)", "Purchase date", "Currency", "CoinGecko id (optional)"])
    await expect(dialog.getByLabel(name, { exact: true })).toHaveCount(1);
  await dialog.getByLabel("Ticker", { exact: true }).fill("ABC");
  await dialog.getByLabel("Quantity", { exact: true }).fill("10");
  await dialog.getByLabel("Avg cost (IDR)").fill("8000");
  await dialog.getByRole("button", { name: "Add holding", exact: true }).click();
  const alert = dialog.getByRole("alert");
  await expect(alert).toHaveText("Couldn't save holding: 'ABC' already exists on that platform. Nothing was changed.");
  await expect(alert).toHaveCSS("color", "rgb(166, 70, 54)");
  await expect(dialog.getByLabel("Ticker", { exact: true })).toHaveValue("ABC");
  await expect(dialog.getByLabel("Avg cost (IDR)")).toHaveValue("8000");
});

test("a holding save stopped at the proxy does not claim that nothing changed", async ({ page }) => {
  const { dialog } = await openHolding(page);
  await page.route("**/api/holdings", (r) => r.fulfill({ status: 502, json: { detail: "backend unreachable" } }));
  await dialog.getByLabel("Ticker", { exact: true }).fill("ABC");
  await dialog.getByLabel("Quantity", { exact: true }).fill("10");
  await dialog.getByLabel("Avg cost (IDR)").fill("8000");
  await dialog.getByRole("button", { name: "Add holding", exact: true }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Couldn't save holding: monai can't be reached. Check your connection, then try again.");
});

test("a double press on a holding sends one request and holds the dialog's buttons", async ({ page }) => {
  const { sent, dialog } = await openHolding(page);
  const release = await hold(page, "**/api/holdings", "POST");
  await dialog.getByLabel("Ticker", { exact: true }).fill("ABC");
  await dialog.getByLabel("Quantity", { exact: true }).fill("10");
  await dialog.getByLabel("Avg cost (IDR)").fill("8000");
  await dialog.getByRole("button", { name: "Add holding", exact: true }).dblclick();
  await expect(dialog.getByRole("button", { name: "Saving…" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeDisabled();
  release();
  await expect(dialog).toHaveCount(0);
  expect(sent.holdings).toHaveLength(1);
});

test("on Investments the dialog keeps its words, and an edit shows rupiah cost in the holding's own currency", async ({ page }) => {
  await page.route("**/api/investments/summary**", (r) =>
    r.fulfill({
      json: {
        total_value: 0, total_unrealized_pnl: 0, asset_type_groups: [],
        groups: [{
          platform_id: 1, platform_name: "Broker A", kind: null, subtotal: 0,
          holdings: [{
            id: 7, ticker: "ABC", currency: "USD", asset_type: "other", quantity: 10, avg_cost: 50000, current_price: null,
            current_value: null, unrealized_pnl: null, realized_pnl: 0, platform_id: 1, price_source: null,
            price_fetched_at: null, is_stale: false,
          }],
        }],
      },
    }),
  );
  await page.route("**/api/investments/history**", (r) => r.fulfill({ json: { points: [] } }));
  await page.route("**/api/platforms", (r) => r.fulfill({ json: [brokerA] }));
  await page.route("**/api/closed-positions**", (r) => r.fulfill({ json: [] }));
  await page.goto("/investments");

  await page.getByRole("button", { name: "Holding options: ABC", exact: true }).click();
  await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
  const edit = page.getByRole("dialog", { name: "Save holding" });
  await expect(edit.getByLabel("Currency", { exact: true })).toHaveValue("USD");
  await expect(edit.getByLabel("Currency", { exact: true })).toBeDisabled();
  await expect(edit.getByLabel("Avg cost (IDR)")).toHaveValue("50000");
  await expect(edit.getByText("Total cost: Rp 500,000", { exact: true })).toBeVisible();
  await edit.getByRole("button", { name: "Cancel" }).click();

  await page.getByRole("button", { name: "Holdings options", exact: true }).click();
  await page.getByRole("menuitem", { name: "Add holding directly", exact: true }).click();
  const create = page.getByRole("dialog", { name: "Add holding directly" });
  await expect(create.getByText("bypassing the event ledger", { exact: false })).toBeVisible();
  await expect(create.getByLabel("Avg cost (IDR)")).toBeVisible();
  await expect(create.getByLabel("Currency", { exact: true })).toBeEnabled();
});

// Step 2's states and the way to fix a mistake (52-04 Task 3).
const NO_PLATFORMS = "No platforms yet. Add one, such as your broker or crypto app, then add what you hold there.";
const NO_PLATFORM_FIRST = "Add a platform first, then add what you hold there.";
const NO_HOLDINGS = "No holdings yet. Add each one with how much you have and what you paid for it on average.";
const FIX_HOLDING = "Something wrong with a holding? Edit or delete it from its menu on Investments.";
const FIX_DOLLAR = "A dollar holding is fixed on its platform's page: choose the platform name above, then Buy & Sell, then edit or delete the buy dated the day you added it.";
const COME_BACK = "Then choose Finish setup in the menu to come back.";
const NAME_TAKEN = "Couldn't save platform: A platform named 'Broker A' already exists. Nothing was changed.";
const PLATFORM_NOT_ADDED = "This platform isn't added yet. Choose Add platform, or clear its fields to go on.";

const held = (id: number, ticker: string, quantity: number, more: Partial<Held> = {}): Held =>
  ({ id, ticker, currency: "IDR", asset_type: "idx_stock", quantity: String(quantity), avg_cost: "8000", ...more });

async function openStep2(page: Page, platforms: Platform[] = [], holdings: Record<number, Held[]> = {}) {
  await mockSetup(page, { ...OPEN, step: 2 });
  const sent = await mockInvesting(page, platforms, holdings);
  await page.goto("/welcome");
  await expect(heading(page, "Add your investments")).toBeVisible();
  return sent;
}

test("no platform: both cards say what to do first, and there is no holding button", async ({ page }) => {
  await openStep2(page);
  await expect(page.getByText(NO_PLATFORMS)).toBeVisible();
  await expect(page.getByText(NO_PLATFORM_FIRST)).toBeVisible();
  await expect(page.getByText("What you own today. Adding it here doesn't take money out of any account.")).toBeVisible();
  await expect(page.getByText("log a holding first", { exact: false })).toHaveCount(0);
  await expect(addHolding(page)).toHaveCount(0);
  await expect(page.getByText(FIX_HOLDING)).toHaveCount(0);
});

test("a platform and nothing held says so, with the button and no fix-it lines", async ({ page }) => {
  await openStep2(page, [{ ...brokerA }]);
  await expect(page.getByText(NO_HOLDINGS)).toBeVisible();
  await expect(addHolding(page)).toBeVisible();
  await expect(page.getByText(NO_PLATFORM_FIRST)).toHaveCount(0);
  await expect(page.getByText(FIX_HOLDING)).toHaveCount(0);
  await expect(page.getByText(COME_BACK)).toHaveCount(0);
});

test("while the lists load there is a skeleton, no claim of emptiness, and the platform form works", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 2 });
  await mockInvesting(page);
  const releasePlatforms = await hold(page, "**/api/platforms");
  const releaseWorth = await hold(page, "**/api/net-worth");
  await page.goto("/welcome");
  await expect(page.getByRole("status", { name: "Loading holdings" })).toBeVisible();
  await expect(page.getByText(NO_PLATFORMS)).toHaveCount(0);
  await expect(page.getByText(NO_PLATFORM_FIRST)).toHaveCount(0);
  await page.getByRole("button", { name: "Add platform", exact: true }).click();
  await expect(page.getByLabel("Platform name", { exact: true })).toBeEditable();
  await expect(page.getByLabel("Platform type", { exact: true })).toBeEditable();
  releasePlatforms();
  releaseWorth();
  await expect(page.getByText(NO_PLATFORM_FIRST)).toBeVisible();
  await expect(page.getByRole("status", { name: "Loading holdings" })).toHaveCount(0);
});

test("a taken platform name is an alert, and the typed name stays", async ({ page }) => {
  await openStep2(page);
  await page.route("**/api/platforms", (r) =>
    r.request().method() === "POST"
      ? r.fulfill({ status: 422, json: { detail: "A platform named 'Broker A' already exists" } })
      : r.fallback(),
  );
  await page.getByRole("button", { name: "Add platform", exact: true }).click();
  await page.getByLabel("Platform name", { exact: true }).fill("Broker A");
  await page.locator("form").getByRole("button", { name: "Add platform", exact: true }).click();
  await expect(alertWith(page, NAME_TAKEN)).toHaveCSS("color", "rgb(166, 70, 54)");
  await expect(page.getByLabel("Platform name", { exact: true })).toHaveValue("Broker A");
});

test("rows say units, cost or nominal, leave out empty rows, and repeat a ticker per platform", async ({ page }) => {
  await openStep2(page, [{ ...brokerA }, { ...brokerUsd }], {
    1: [
      held(1, "ABC", 1),
      held(2, "XYZ", 10),
      held(3, "GONE", 0),
      held(4, "BOND1", 5000000, { asset_type: "bond", avg_cost: "1" }),
    ],
    2: [held(5, "ABC", 10, { currency: "USD", avg_cost: "1600000" })],
  });
  await expect(rows(page)).toHaveCount(4);
  await expect(rows(page).nth(0)).toHaveText("ABCIDR1 unit · average cost 8,000 IDR");
  await expect(rows(page).nth(1)).toHaveText("XYZIDR10 units · average cost 8,000 IDR");
  await expect(rows(page).nth(2)).toHaveText("BOND1IDRNominal 5,000,000 IDR");
  await expect(rows(page).nth(3)).toHaveText("ABCUSD10 units · average cost 1,600,000 IDR, converted from dollars");
  await expect(page.getByText("GONE", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Broker B" })).toHaveAttribute("href", "/investments/2");
});

for (const [what, url] of [["holdings", "**/api/net-worth"], ["platform list", "**/api/platforms"]] as const) {
  test(`when the ${what} won't load, the line offers Try again and nothing claims to be empty`, async ({ page }) => {
    await mockSetup(page, { ...OPEN, step: 2 });
    await mockInvesting(page, [{ ...brokerA }]);
    let fail = true;
    await page.route(url, (r) => (fail ? r.fulfill({ status: 500, json: { detail: "synthetic failure" } }) : r.fallback()));
    await page.goto("/welcome");
    await expect(alertWith(page, "Couldn't load your holdings: synthetic failure.")).toBeVisible();
    for (const claim of [NO_PLATFORMS, NO_PLATFORM_FIRST, NO_HOLDINGS]) await expect(page.getByText(claim)).toHaveCount(0);
    if (url === "**/api/net-worth") {
      await addHolding(page).click();
      await holdingDialog(page).getByRole("button", { name: "Cancel" }).click();
    }
    fail = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByText(NO_HOLDINGS)).toBeVisible();
    await expect(alertWith(page, "Couldn't load your holdings")).toHaveCount(0);
  });
}

test("a rupiah holding points to Investments, and there each row offers Edit and Delete", async ({ page }) => {
  await openStep2(page, [{ ...brokerA }], { 1: [held(1, "ABC", 10)] });
  await expect(page.getByText(FIX_HOLDING)).toBeVisible();
  await expect(page.getByText(COME_BACK)).toBeVisible();
  await expect(page.getByText(FIX_DOLLAR)).toHaveCount(0);
  await page.route("**/api/investments/summary**", (r) =>
    r.fulfill({
      json: {
        total_value: 0, total_unrealized_pnl: 0, asset_type_groups: [],
        groups: [{
          platform_id: 1, platform_name: "Broker A", kind: null, subtotal: 0,
          holdings: [{
            id: 1, ticker: "ABC", currency: "IDR", asset_type: "idx_stock", quantity: 10, avg_cost: 8000,
            current_price: null, current_value: null, unrealized_pnl: null, realized_pnl: 0, platform_id: 1,
            price_source: null, price_fetched_at: null, is_stale: false,
          }],
        }],
      },
    }),
  );
  await page.route("**/api/investments/history**", (r) => r.fulfill({ json: { points: [] } }));
  await page.route("**/api/closed-positions**", (r) => r.fulfill({ json: [] }));
  await page.getByRole("link", { name: "Investments", exact: true }).click();
  await expect(page).toHaveURL(/\/investments$/, COLD);
  await page.getByRole("button", { name: "Holding options: ABC", exact: true }).click();
  await expect(page.getByRole("menuitem", { name: "Edit", exact: true })).toBeVisible();
  await expect(page.getByRole("menuitem", { name: "Delete", exact: true })).toBeVisible();
});

test("a wrong dollar holding is fixed by the clicks the text names", async ({ page }) => {
  await openStep2(page, [{ ...brokerA }], { 1: [held(5, "ABC", 10, { currency: "USD", avg_cost: "50000" })] });
  await expect(page.getByText(FIX_DOLLAR)).toBeVisible();
  const writes: string[] = [];
  await page.route("**/api/platforms/1/detail", (r) =>
    r.fulfill({
      json: {
        platform_id: 1, platform_name: "Broker A", kind: null, total_value: 0, unrealized_pnl: 0, total_realized_pnl: 0,
        holdings: [],
      },
    }),
  );
  await page.route("**/api/portfolio-events?platform_id=1", (r) =>
    r.fulfill({
      json: [{
        id: 9, ticker: "ABC", event_type: "buy", quantity: 10, filled_quantity: 10, price: 5, currency: "USD",
        date: "2026-03-04", platform_id: 1, transaction_id: null, cash_amount: null, fee: null, fee_kind: null,
      }],
    }),
  );
  await page.route("**/api/portfolio-events/9", (r) => {
    writes.push(`${r.request().method()} ${r.request().postData() ?? ""}`.trim());
    return r.fulfill({ json: {} });
  });

  await page.getByRole("link", { name: "Broker A" }).click();
  await expect(page).toHaveURL(/\/investments\/1$/, COLD);
  await page.getByRole("button", { name: "Buy & Sell", exact: true }).click();
  const menu = page.getByRole("button", { name: "Event options: buy of ABC on 2026-03-04", exact: true });
  await menu.click();
  await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
  const edit = page.getByRole("dialog", { name: "Edit event" });
  await edit.locator("#holding-price").fill("6");
  await edit.getByRole("button", { name: "Save changes", exact: true }).click();
  await expect(edit).toHaveCount(0);
  await menu.click();
  page.once("dialog", (d) => void d.accept());
  await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
  await expect.poll(() => writes.length).toBe(2);
  expect(writes[0]).toContain('"price":6');
  expect(writes[1]).toBe("DELETE");
  await page.getByRole("link", { name: "Finish setup", exact: true }).click();
  await expect(heading(page, "Add your investments")).toBeVisible();
});

for (const [button, platforms] of [["Skip this step", []], ["Continue", [{ ...brokerA }]]] as const) {
  test(`a platform typed but not added stops ${button}`, async ({ page }) => {
    const puts = await mockSetup(page, { ...OPEN, step: 2 });
    await mockInvesting(page, platforms.map((p) => ({ ...p })));
    await page.goto("/welcome");
    await expect(forward(page, button)).toBeVisible();
    await page.getByRole("button", { name: "Add platform", exact: true }).click();
    await page.getByLabel("Platform name", { exact: true }).fill("Broker B");
    await forward(page, button).click();
    await expect(alertWith(page, PLATFORM_NOT_ADDED)).toBeVisible();
    await expect(page.locator("form").getByRole("button", { name: "Add platform", exact: true })).toBeFocused();
    await expect(page).toHaveURL(/\/welcome$/);
    expect(puts).toEqual([]);
    await page.getByLabel("Platform name", { exact: true }).fill("");
    await expect(alertWith(page, PLATFORM_NOT_ADDED)).toHaveCount(0);
    await forward(page, button).click();
    await expect(page).toHaveURL(/\/welcome\?step=3$/);
  });
}

// Step 3 and the chat's guide strip (52-05).
const APPROVAL = "You ask for a change in your own words, and monai shows a card with exactly what it will save. Approve saves it. Reject throws it away. If you do neither, nothing is saved.";
const STRIP = "Ask a question, then ask for a change";
const BALANCES_QUESTION = "What are my account balances?";
const TID = "00000000-0000-4000-8000-0000000000f5";
const UID = "00000000-0000-4000-8000-0000000000f6";

const strip = (page: Page, name = STRIP) => page.getByRole("region", { name, exact: true });
const composer = (page: Page) => page.getByLabel("Ask monai a question");
const examples = (page: Page) => page.getByTestId("example-question");
const prompts = (page: Page) => page.getByTestId("setup-prompt");
const questionPrompt = (page: Page) => prompts(page).filter({ hasText: "A question" });
const changePrompt = (page: Page) => prompts(page).filter({ hasText: "A change" });
const finish = (page: Page) => page.getByRole("button", { name: "Finish", exact: true });
const finishEntry = (page: Page) => page.locator(".app-sidebar").getByRole("link", { name: "Finish setup", exact: true });
const caret = (page: Page) => composer(page).evaluate((el: HTMLInputElement) => [el.selectionStart, el.selectionEnd]);
const savings: Account = own(1, "Savings");

// The answered turn as the server stored it; the page re-reads the thread after a run.
const stored = (id: string, seq: number, role: string, content: string) =>
  ({ id, seq, role, content, status: "complete", created_at: "2026-01-01T00:00:00Z" });
const answeredTurn = [stored(UID, 1, "user", BALANCES_QUESTION), stored(TID, 2, "assistant", "Synthetic answer")];

// The chat's own reads; `accounts` null makes the list fail.
async function mockChat(page: Page, accounts: Account[] | null = [savings], messages: unknown[] = answeredTurn) {
  await page.route(/\/api\/threads$/, (r) => r.fulfill({ json: [] }));
  await page.route(new RegExp(`/api/threads/${TID}$`), (r) => r.fulfill({ json: { id: TID, messages, active_run: null } }));
  await page.route("**/api/accounts", (r) =>
    r.fulfill(accounts ? { json: accounts } : { status: 500, json: { detail: "synthetic failure" } }),
  );
}

const answered: StreamScript = [
  { data: { type: "thread", thread_id: TID, user_message_id: UID }, at: 0 },
  { data: { type: "answer", text: "Synthetic answer", proposals: [], trace: [] }, at: 20 },
  { data: "[DONE]", at: 30 },
];

test("step 3 explains approval and opens the real chat in setup mode", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  await page.goto("/welcome?step=3");
  await expect(heading(page, "Try the chat")).toBeVisible();
  await expect(page.getByText(APPROVAL, { exact: true })).toBeVisible();
  await expect(finish(page)).toBeEnabled();
  await page.getByRole("button", { name: "Open the chat", exact: true }).click();
  await expect(page).toHaveURL(/\/chat\?setup=1$/, COLD);
  await expect(strip(page)).toBeVisible();
});

test("in setup the strip replaces the examples, and the question prompt fills the box without sending", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockChat(page);
  await mockStreams(page, [answered]);
  await page.goto("/chat?setup=1");
  await expect(strip(page)).toBeVisible(COLD);
  await expect(strip(page).getByText("Step 3 of 3", { exact: true })).toBeVisible();
  await expect(strip(page).getByRole("link", { name: "Back to step 2" })).toHaveAttribute("href", "/welcome?step=2");
  await expect(prompts(page)).toHaveCount(2);
  await expect(examples(page)).toHaveCount(0);
  const h = (await page.getByRole("heading", { level: 1 }).boundingBox())!;
  const s = (await strip(page).boundingBox())!;
  expect(s.y).toBeGreaterThan(h.y + h.height);
  expect(s.y + s.height).toBeLessThan((await composer(page).boundingBox())!.y);
  await questionPrompt(page).click();
  await expect(composer(page)).toHaveValue(BALANCES_QUESTION);
  await expect(composer(page)).toBeFocused();
  expect(await caret(page)).toEqual([BALANCES_QUESTION.length, BALANCES_QUESTION.length]);
  expect(await queryBodies(page)).toEqual([]);
});

for (const [what, accounts, sentence] of [
  [
    "your own liquid account first",
    [own(1, "Broker cash", { type: "investment" }), own(2, "Joint", { is_owner: false, owner_username: "alex" }), own(3, "Savings")],
    "Add an expense from Savings: ",
  ],
  ["a shared account when none is yours", [own(2, "Joint", { is_owner: false, owner_username: "alex" })], "Add an expense from Joint: "],
  ["no account when the list won't load", null, "Add an expense: "],
] as const) {
  test(`the change prompt names ${what}`, async ({ page }) => {
    await mockSetup(page, OPEN);
    await mockChat(page, accounts && [...accounts]);
    await page.goto("/chat?setup=1");
    await expect(changePrompt(page)).toContainText(sentence.trim(), COLD);
    await changePrompt(page).click();
    await expect(composer(page)).toHaveValue(sentence);
    await expect(composer(page)).toBeFocused();
    expect(await caret(page)).toEqual([sentence.length, sentence.length]);
  });
}

test("the change prompt is one bone while the accounts load, and the question prompt works", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockChat(page);
  const release = await hold(page, "**/api/accounts");
  await page.goto("/chat?setup=1");
  await expect(prompts(page)).toHaveCount(1, COLD);
  await expect(strip(page).locator(".bone")).toHaveCount(1);
  await questionPrompt(page).click();
  await expect(composer(page)).toHaveValue(BALANCES_QUESTION);
  release();
  await expect(prompts(page)).toHaveCount(2);
});

test("the strip stays once the first answer has made a thread", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockChat(page);
  await mockStreams(page, [answered]);
  await page.goto("/chat?setup=1");
  await questionPrompt(page).click();
  await composer(page).press("Enter");
  await expect(page.getByLabel("Conversation").getByText("Synthetic answer")).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/chat\\?thread=${TID}$`));
  await expect(strip(page)).toBeVisible();
  await expect(prompts(page)).toHaveCount(2);
});

test("a saved step 3 shows the strip on plain /chat", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  await page.goto("/chat");
  await expect(strip(page)).toBeVisible(COLD);
  await expect(examples(page)).toHaveCount(0);
});

for (const [what, setup, url] of [
  ["finished setup, even with ?setup=1", { ...OPEN, step: 3, done: true }, "/chat?setup=1"],
  ["setup put off at step 3", { ...OPEN, step: 3, deferred: true }, "/chat"],
  ["an earlier step", { ...OPEN, step: 2 }, "/chat"],
] as const) {
  test(`no strip for ${what}`, async ({ page }) => {
    await mockSetup(page, { ...setup, skipped: [] });
    await mockChat(page);
    await page.goto(url);
    await expect(examples(page)).toHaveCount(5, COLD);
    await expect(strip(page)).toHaveCount(0);
  });
}

test("A2: no example question shows before the setup state is known", async ({ page }) => {
  await mockSetup(page);
  await mockChat(page);
  const release = await hold(page, "**/api/auth/me");
  await page.goto("/chat");
  await expect(composer(page)).toBeVisible(COLD);
  // The page has to be running before the absence means anything.
  await composer(page).fill("x");
  await expect(composer(page)).toHaveValue("x");
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeEnabled();
  await expect(examples(page)).toHaveCount(0);
  release();
  await expect(examples(page)).toHaveCount(5);
});

test("Finish in step 3 marks setup done once and the sidebar entry is gone", async ({ page }) => {
  const puts = await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  await page.goto("/welcome?step=3");
  await finish(page).click();
  await expect(page).toHaveURL(/\/overview$/, COLD);
  await expect(page.locator(".app-sidebar")).toBeVisible();
  await expect(finishEntry(page)).toHaveCount(0);
  expect(puts).toEqual([{ done: true }]);
});

test("Finish in the strip marks setup done once and the sidebar entry goes without a reload", async ({ page }) => {
  const puts = await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  await page.goto("/chat");
  await expect(finishEntry(page)).toBeVisible(COLD);
  await page.evaluate(() => Object.assign(window, { __sameDocument: true }));
  await finish(page).click();
  await expect(page).toHaveURL(/\/overview$/, COLD);
  await expect(finishEntry(page)).toHaveCount(0);
  expect(await page.evaluate(() => "__sameDocument" in window)).toBe(true);
  expect(puts).toEqual([{ done: true }]);
});

test("Skip setup for now in the strip is stored, then opens Overview", async ({ page }) => {
  const puts = await mockSetup(page, OPEN);
  await mockChat(page);
  await page.goto("/chat?setup=1");
  await strip(page).getByRole("button", { name: "Skip setup for now" }).click(COLD);
  await expect(page).toHaveURL(/\/overview$/, COLD);
  expect(puts).toEqual([{ deferred: true }]);
});

// The unfinished sentence, and a chat that can't answer (52-05, D-20/D-22).
const HINT = "Add the amount and what it was for first.";
const FAILED = "The chat can't answer right now";
const NO_ACCOUNT = "Add an account first";
const SENTENCE = "Add an expense from Savings: ";
const INK = "rgb(35, 32, 27)";
const GHOST = "rgb(242, 239, 232)";
const FINISH_FAILED = "Couldn't finish setup: synthetic failure. Try again.";
const SKIP_FAILED = "Couldn't save that: synthetic failure. Overview will keep opening setup until it's saved.";

const askButton = (page: Page) => page.getByRole("button", { name: "Ask", exact: true });
const composerNote = (page: Page) => page.getByTestId("composer-note");
const askAgain = (page: Page) => strip(page, FAILED).getByRole("button", { name: "Ask again", exact: true });
const conversation = (page: Page) => page.getByLabel("Conversation");

const errorStream = (code: string): StreamScript => [
  { data: { type: "error", code }, at: 0 },
  { data: "[DONE]", at: 10 },
];
const slowAnswer: StreamScript = [
  { data: { type: "answer", text: "Synthetic answer", proposals: [], trace: [] }, at: 1500 },
  { data: "[DONE]", at: 1510 },
];
const userMessage = { id: UID, seq: 1, role: "user", content: "Synthetic question", status: "complete", created_at: "2026-01-01T00:00:00Z" };

async function openSetupChat(page: Page, scripts: StreamScript[] = [answered], accounts: Account[] | null = [savings]) {
  const puts = await mockSetup(page, OPEN);
  await mockChat(page, accounts);
  await mockStreams(page, scripts);
  await page.goto("/chat?setup=1");
  await expect(page.getByTestId("setup-prompt").first()).toBeVisible(COLD);
  return puts;
}

test("the untouched sentence can't be sent, with or without its trailing space", async ({ page }) => {
  await openSetupChat(page);
  await changePrompt(page).click();
  await expect(composer(page)).toHaveValue(SENTENCE);
  expect(await composer(page).inputValue()).not.toMatch(/\d/);
  for (const value of [SENTENCE, SENTENCE.trimEnd()]) {
    await composer(page).fill(value);
    await expect(askButton(page)).toHaveAttribute("aria-disabled", "true");
    await expect(askButton(page)).toHaveAccessibleDescription(HINT);
    await expect(composerNote(page)).toHaveText(HINT);
    await askButton(page).click({ force: true });
    await composer(page).press("Enter");
    await expect(composer(page)).toHaveValue(value);
    expect(await queryBodies(page)).toEqual([]);
  }
  await composer(page).fill(SENTENCE);
  await composer(page).press("End");
  await composer(page).pressSequentially("5 for lunch");
  await expect(composerNote(page)).toHaveCount(0);
  await expect(askButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await askButton(page).click();
  await expect(conversation(page).getByText("Synthetic answer")).toBeVisible();
  expect(await queryBodies(page)).toEqual([{ question: `${SENTENCE}5 for lunch` }]);
});

test("Stop stays usable while the unfinished sentence sits in the box, and is not a failure", async ({ page }) => {
  await openSetupChat(page, [[
    { data: { type: "thread", thread_id: TID, user_message_id: UID }, at: 0 },
    { data: { type: "run", run_id: "00000000-0000-4000-8000-0000000000f7" }, at: 0 },
    { data: { type: "token", delta: "Synth", iteration: 0 }, at: 10 },
    { data: "[DONE]", at: 60_000 },
  ]]);
  await questionPrompt(page).click();
  await composer(page).press("Enter");
  await changePrompt(page).click();
  const stop = page.getByRole("button", { name: "Stop" });
  await expect(stop).not.toHaveAttribute("aria-disabled", "true");
  await stop.click();
  await expect(askButton(page)).toBeVisible();
  await expect(strip(page)).toBeVisible();
  await expect(strip(page, FAILED)).toHaveCount(0);
  await expect(prompts(page)).toHaveCount(2);
});

for (const code of Object.keys(ERROR_COPY)) {
  test(`a ${code} error turns the strip into how approval works, with a way on`, async ({ page }) => {
    await openSetupChat(page, [errorStream(code)]);
    await questionPrompt(page).click();
    await composer(page).press("Enter");
    const failed = strip(page, FAILED);
    await expect(failed).toBeVisible();
    await expect(failed).toContainText("You can finish setup and use the chat later. This is how it works:");
    await expect(failed.getByText(APPROVAL, { exact: true })).toBeVisible();
    await expect(askAgain(page)).toBeEnabled();
    await expect(finish(page)).toBeEnabled();
    await expect(failed.getByRole("button", { name: "Skip setup for now" })).toBeEnabled();
    await expect(prompts(page)).toHaveCount(0);
    await expect(conversation(page)).toContainText(ERROR_COPY[code].title);
    await expect(failed).not.toContainText(ERROR_COPY[code].title);
  });
}

test("Ask again in the strip retries the question, and the prompts come back", async ({ page }) => {
  await openSetupChat(page, [errorStream("connection"), slowAnswer]);
  await questionPrompt(page).click();
  await composer(page).press("Enter");
  await askAgain(page).click();
  await expect(composer(page)).toBeFocused();
  await expect(prompts(page)).toHaveCount(2);
  await expect(strip(page, FAILED)).toHaveCount(0);
  await expect(conversation(page).getByText("Synthetic answer")).toBeVisible();
  const bodies = (await queryBodies(page)) as { question: string }[];
  expect(bodies.map((b) => b.question)).toEqual([BALANCES_QUESTION, BALANCES_QUESTION]);
});

test("a thread that won't load shows the same version, and Ask again loads it", async ({ page }) => {
  await mockSetup(page, OPEN);
  await mockChat(page);
  let fail = true;
  const answer = { id: TID, seq: 2, role: "assistant", content: "Synthetic answer", status: "complete", created_at: "2026-01-01T00:00:01Z" };
  await page.route(new RegExp(`/api/threads/${TID}$`), (r) =>
    fail ? r.fulfill({ status: 500, json: {} }) : r.fulfill({ json: { id: TID, messages: [userMessage, answer], active_run: null } }),
  );
  await page.goto(`/chat?setup=1&thread=${TID}`);
  await expect(strip(page, FAILED)).toBeVisible(COLD);
  fail = false;
  await askAgain(page).click();
  await expect(composer(page)).toBeFocused();
  await expect(conversation(page).getByText("Synthetic answer")).toBeVisible();
  await expect(strip(page)).toBeVisible();
});

test("a last question without an answer shows the same version, and Ask again asks it", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page, [savings], [userMessage]);
  await mockStreams(page, [slowAnswer]);
  await page.goto(`/chat?thread=${TID}`);
  await expect(strip(page, FAILED)).toBeVisible(COLD);
  await askAgain(page).click();
  await expect(composer(page)).toBeFocused();
  await expect(strip(page)).toBeVisible();
  await expect.poll(async () => ((await queryBodies(page)) as { question: string }[]).map((b) => b.question)).toEqual(["Synthetic question"]);
});

test("with no account the chat strip says to add one", async ({ page }) => {
  const puts = await mockSetup(page, OPEN);
  await mockChat(page, [own(1, "Broker cash", { type: "investment" })]);
  await page.goto("/chat?setup=1");
  const none = strip(page, NO_ACCOUNT);
  await expect(none).toBeVisible(COLD);
  await expect(none.getByText(APPROVAL, { exact: true })).toBeVisible();
  await expect(none.getByRole("link", { name: "Add an account", exact: true })).toHaveAttribute("href", "/welcome?step=1");
  await expect(prompts(page)).toHaveCount(0);
  await expect(none.getByRole("button", { name: "Skip setup for now" })).toBeEnabled();
  await finish(page).click();
  await expect(page).toHaveURL(/\/overview$/, COLD);
  expect(puts).toEqual([{ done: true }]);
});

test("with no account step 3 offers step 1, and Finish is the ink button", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page, []);
  await page.goto("/welcome?step=3");
  await expect(page.getByText("You haven't added an account yet, so there's nothing to ask about.")).toBeVisible();
  await expect(page.getByText(APPROVAL, { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Open the chat" })).toHaveCount(0);
  const add = page.getByRole("button", { name: "Add an account", exact: true });
  await expect(add).toHaveCSS("background-color", GHOST);
  await expect(finish(page)).toHaveCSS("background-color", INK);
  await add.click();
  await expect(heading(page, "Add your accounts")).toBeVisible();
  await expect(page).toHaveURL(/\/welcome\?step=1$/);
});

test("a list that won't load leaves step 3 as normal, with Finish as the quiet button", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page, null);
  const read = page.waitForResponse("**/api/accounts");
  await page.goto("/welcome?step=3");
  await read;
  await expect(page.getByRole("button", { name: "Open the chat" })).toHaveCSS("background-color", INK);
  await expect(finish(page)).toHaveCSS("background-color", GHOST);
  await expect(page.getByRole("button", { name: "Add an account" })).toHaveCount(0);
});

for (const [where, url] of [["step 3", "/welcome?step=3"], ["the strip", "/chat"]] as const) {
  test(`a Finish that fails in ${where} stays and says so`, async ({ page }) => {
    await mockSetup(page, { ...OPEN, step: 3 }, 500);
    await mockChat(page);
    await page.goto(url);
    await finish(page).click(COLD);
    await expect(alertWith(page, FINISH_FAILED)).toBeVisible();
    await expect(finish(page)).toBeEnabled();
    expect(new URL(page.url()).pathname + new URL(page.url()).search).toBe(url);
  });
}

test("a skip that fails in the strip says so", async ({ page }) => {
  await mockSetup(page, OPEN, 500);
  await mockChat(page);
  await page.goto("/chat?setup=1");
  const button = strip(page).getByRole("button", { name: "Skip setup for now" });
  await button.click(COLD);
  await expect(alertWith(page, SKIP_FAILED)).toBeVisible();
  await expect(button).toBeEnabled();
  await expect(page).toHaveURL(/\/chat\?setup=1$/);
});

test("Finishing holds step 3's buttons, so a double press sends one request", async ({ page }) => {
  const puts = await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  const release = await hold(page, "**/api/me/onboarding", "PUT");
  await page.goto("/welcome?step=3");
  await finish(page).dblclick();
  await expect(page.getByRole("button", { name: "Finishing…" })).toBeDisabled();
  for (const name of ["Skip setup for now", "Open the chat", "Back"])
    await expect(page.getByRole("button", { name, exact: true })).toBeDisabled();
  release();
  await expect(page).toHaveURL(/\/overview$/, COLD);
  expect(puts).toEqual([{ done: true }]);
});

// The whole walk writes only what the person entered (52-05, D-24).
function writeLog(page: Page) {
  const log: string[] = [];
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (path.startsWith("/api/") && r.method() !== "GET") log.push(`${r.method()} ${path}`);
  });
  return log;
}
const SAVE = "PUT /api/me/onboarding";

for (const [what, account, saves] of [
  ["with every step skipped", null, [{ step: 2, skipped: [1] }, { step: 3, skipped: [1, 2] }, { done: true }]],
  ["with one account added", "Savings", [{ step: 2, skipped: [] }, { step: 3, skipped: [2] }, { done: true }]],
] as const) {
  test(`the walk ${what} writes nothing else`, async ({ page }) => {
    const log = writeLog(page);
    const puts = await mockSetup(page, OPEN);
    await mockInvesting(page);
    await mockAccounts(page);
    await page.goto("/welcome");
    if (account) {
      await nameField(page).fill(account);
      await addAccount(page).click();
      await expect(rows(page)).toHaveCount(1);
    }
    await forward(page, account ? "Continue" : "Skip this step").click();
    await expect(heading(page, "Add your investments")).toBeVisible();
    await forward(page, "Skip this step").click();
    await expect(heading(page, "Try the chat")).toBeVisible();
    await finish(page).click();
    await expect(page).toHaveURL(/\/overview$/, COLD);
    await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
    await page.waitForTimeout(1000); // a late write would have left by now
    expect(log).toEqual([...(account ? ["POST /api/accounts"] : []), SAVE, SAVE, SAVE]);
    expect(puts).toEqual(saves);
  });
}

test("Tab goes through step 3 in reading order", async ({ page }) => {
  await mockSetup(page, { ...OPEN, step: 3 });
  await mockChat(page);
  await page.goto("/welcome?step=3");
  await expect(page.getByRole("button", { name: "Open the chat" })).toBeVisible();
  for (const name of ["Skip setup for now", "Open the chat", "Back", "Finish"]) {
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name, exact: true })).toBeFocused();
  }
});

test("the strip's buttons come before the composer", async ({ page }) => {
  await openSetupChat(page);
  await questionPrompt(page).focus();
  for (const target of [
    changePrompt(page),
    finish(page),
    strip(page).getByRole("link", { name: "Back to step 2" }),
    strip(page).getByRole("button", { name: "Skip setup for now" }),
  ]) {
    await page.keyboard.press("Tab");
    await expect(target).toBeFocused();
  }
  const skipButton = (await strip(page).getByRole("button", { name: "Skip setup for now" }).elementHandle())!;
  expect(
    await composer(page).evaluate((el, before) => !!(before.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING), skipButton),
  ).toBe(true);
});
