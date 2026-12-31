// Opt-in release check (Phase 52, D-24/D-25): two people in two browsers on a real backend, on the
// throwaway database monai_test_e2e. Never the live `monai` database, the live :8001 / :3001 stack
// or a real model. Skipped unless E2E_HOUSEHOLD is set. Synthetic values only.
//
// Run it from ui/ with a temporary, untracked playwright.household.config.ts (delete it after):
//   CI=1 E2E_HOUSEHOLD=1 PLAYWRIGHT_CHROMIUM_PATH=<chromium> npx playwright test --config playwright.household.config.ts
// That config matches this spec only, one worker, trace off, and starts two servers, never reused:
//   1. from the repository root, on port 8097: drop and create monai_test_e2e through the
//      `postgres` database, then upgrade it from a temporary copy of alembic/ (and alembic.ini)
//      that leaves out data/corrections_*.csv, the gitignored fixture a fresh install doesn't have,
//        .venv/bin/alembic -c <copy>/alembic.ini upgrade head
//        .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8097
//      with DATABASE_URL naming monai_test_e2e (built from POSTGRES_PASSWORD), MONAI_ADMIN_USERNAME,
//      MONAI_API_KEY, MONAI_APPROVER_KEY, OLLAMA_BASE_URL and ALL_PROXY at a dead port, and
//      NO_PROXY for localhost
//   2. from ui/, on port 3097: npx next dev -H 127.0.0.1 -p 3097
//      with MONAI_API, MONAI_API_KEY and MONAI_APPROVER_KEY
// with baseURL http://localhost:3097: Next turns a 127.0.0.1 redirect into localhost, and a second
// sign-in would then set its cookie on a host the spec's own requests don't send it to
// and sets for this spec: E2E_DATABASE_URL, E2E_SCRATCH_DB_CONFIRMED=monai_test_e2e, E2E_BACKEND,
// MONAI_API, MONAI_API_KEY and MONAI_APPROVER_KEY.
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import path from "node:path";

import { expect, test, type APIRequestContext, type BrowserContext, type Page } from "@playwright/test";

import { INBOX_SURFACE_HEADER } from "../app/lib/approverAllowlist";

test.skip(!process.env.E2E_HOUSEHOLD, "two-browser household check runs only with E2E_HOUSEHOLD set");
test.describe.configure({ mode: "serial" });

const ROOT = path.resolve(__dirname, "../..");
const SCRATCH = "monai_test_e2e";
const QUESTION = "What are my account balances?";
const day = new Date(Date.now() - 86_400_000).toLocaleDateString("en-CA", { timeZone: "Asia/Jakarta" });

let BACKEND = "";
let adminContext: BrowserContext;
let alexContext: BrowserContext;
let admin: Page;
let alex: Page;
const adminPassword = randomBytes(18).toString("base64url");
const alexPassword = randomBytes(18).toString("base64url");
let adminShared = 0;
let adminPrivate = 0;
let alexSavings = 0;

function refuseUnlessScratch() {
  let db: URL;
  try {
    db = new URL(process.env.E2E_DATABASE_URL ?? "");
  } catch {
    throw new Error("E2E_DATABASE_URL is missing or unreadable"); // never echo it: it holds a password
  }
  // A ?dbname= would replace the path database at connect time.
  if (db.pathname !== `/${SCRATCH}` || db.search !== "") throw new Error(`E2E_DATABASE_URL must name ${SCRATCH}`);
  if (process.env.E2E_SCRATCH_DB_CONFIRMED !== SCRATCH) throw new Error(`Set E2E_SCRATCH_DB_CONFIRMED=${SCRATCH}`);
  BACKEND = process.env.E2E_BACKEND ?? "";
  if (!BACKEND || BACKEND.includes(":8001") || BACKEND.includes(":3001")) {
    throw new Error("E2E_BACKEND must be a scratch backend, never the live :8001 / :3001 stack");
  }
  if (process.env.MONAI_API !== BACKEND) throw new Error("MONAI_API (the Next proxy target) must equal E2E_BACKEND");
  const { MONAI_API_KEY: api, MONAI_APPROVER_KEY: approver } = process.env;
  if (!api || !approver || api === approver) throw new Error("MONAI_API_KEY and MONAI_APPROVER_KEY must be set and differ");
}

// A browser's own /api calls, through the Next proxy, as whoever is signed in there.
const read = async (page: Page, url: string) => {
  const r = await page.request.get(url, { headers: INBOX_SURFACE_HEADER });
  expect(r.status(), url).toBe(200);
  return r.json();
};
const create = async (page: Page, url: string, data: object) => {
  const r = await page.request.post(url, { data });
  expect(r.status(), url).toBe(201);
  return r.json();
};
type Named = { id: number; name: string };
type Tx = { id: number; account_id: number | null; merchant: string | null };

// MCP acts as the admin, so a proposal needs no model.
async function propose(request: APIRequestContext, account: string, merchant: string, amount: number): Promise<string> {
  const base = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    MONAI_API_KEY: process.env.MONAI_API_KEY!,
  };
  const init = await request.post(`${BACKEND}/mcp/`, {
    headers: base,
    data: {
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "e2e", version: "0" } },
    },
  });
  expect(init.status()).toBe(200);
  const headers = { ...base, "mcp-session-id": init.headers()["mcp-session-id"] };
  const ack = await request.post(`${BACKEND}/mcp/`, { headers, data: { jsonrpc: "2.0", method: "notifications/initialized" } });
  expect(ack.status()).toBe(202);
  const r = await request.post(`${BACKEND}/mcp/`, {
    headers,
    data: {
      jsonrpc: "2.0",
      id: 2,
      method: "tools/call",
      params: { name: "propose_transactions", arguments: { rows: [{ date: day, amount, account, merchant }] } },
    },
  });
  expect(r.status()).toBe(200);
  const { result } = JSON.parse((await r.text()).split("\n").find((l) => l.startsWith("data:"))!.slice(5).trim());
  expect(result.isError).toBe(false);
  return result.structuredContent.proposal_id;
}

test.beforeAll(async ({ browser, baseURL }) => {
  refuseUnlessScratch();
  adminContext = await browser.newContext({ baseURL });
  alexContext = await browser.newContext({ baseURL });
  admin = await adminContext.newPage();
  alex = await alexContext.newPage();
});

test.afterAll(async () => {
  await adminContext?.close();
  await alexContext?.close();
});

test("the admin of a fresh database sets a password from a reset link and lands on setup", async () => {
  const out = execFileSync(path.join(ROOT, ".venv/bin/python"), ["-m", "backend.users", "reset-link", "admin"], {
    cwd: ROOT,
    env: { ...process.env, DATABASE_URL: process.env.E2E_DATABASE_URL },
    encoding: "utf8",
  });
  const link = out.split("\n")[0].trim();
  expect(link.startsWith("/reset/"), "the first line is the reset path").toBe(true); // never print the token

  await admin.goto(link);
  await admin.getByLabel("New password", { exact: true }).fill(adminPassword);
  await admin.getByLabel("Confirm new password").fill(adminPassword);
  await admin.getByRole("button", { name: "Set password" }).click();
  await expect(admin).toHaveURL(/\/welcome$/);
  await expect(admin.getByRole("heading", { level: 1, name: "Add your accounts" })).toBeVisible();

  adminShared = (await create(admin, "/api/accounts", { name: "Household Bills", type: "liquid", currency: "IDR", opening_balance: 750000 })).id;
  adminPrivate = (await create(admin, "/api/accounts", { name: "Admin Private", type: "liquid", currency: "IDR", opening_balance: 300000 })).id;
  await create(admin, "/api/platforms", { name: "Admin Broker", currency: "IDR" });
});

test("an invited person walks setup with the model unreachable and leaves only their own rows", async () => {
  await admin.goto("/settings");
  await admin.getByRole("button", { name: "Invite someone" }).click();
  const invite = await admin.locator('[aria-labelledby="people-link-heading"] input').inputValue();
  expect(invite.includes("/invite/"), "an invite link is shown").toBe(true);

  await alex.goto(invite);
  await alex.getByLabel("Username").fill("alex");
  await alex.getByLabel("Password", { exact: true }).fill(alexPassword);
  await alex.getByLabel("Confirm password").fill(alexPassword);
  await alex.getByRole("button", { name: "Create account" }).click();
  await expect(alex).toHaveURL(/\/welcome$/);

  await alex.getByLabel("Name", { exact: true }).fill("Savings");
  await alex.getByLabel("Balance today (IDR)").fill("500000");
  await alex.getByRole("button", { name: "Add account" }).click();
  await expect(alex.getByRole("status").filter({ hasText: "Savings was added." })).toBeVisible();
  await alex.getByRole("button", { name: "Continue" }).click();

  await expect(alex.getByRole("heading", { level: 1, name: "Add your investments" })).toBeVisible();
  await alex.getByRole("button", { name: "Add platform", exact: true }).click();
  await alex.getByPlaceholder("Platform name").fill("Broker A");
  await alex.locator("form").getByRole("button", { name: "Add platform", exact: true }).click();
  await alex.getByRole("button", { name: "Add holding", exact: true }).click();
  const dialog = alex.getByRole("dialog", { name: "Add holding" });
  await dialog.getByLabel("Ticker", { exact: true }).fill("ABC");
  await dialog.getByLabel("Asset type", { exact: true }).selectOption("other");
  await dialog.getByLabel("Quantity", { exact: true }).fill("10");
  await dialog.getByLabel("Avg cost (IDR)").fill("5000");
  await dialog.getByRole("button", { name: "Add holding", exact: true }).click();
  await expect(alex.getByRole("status").filter({ hasText: "Holding added." })).toBeVisible();
  await alex.getByRole("button", { name: "Continue" }).click();

  await alex.getByRole("button", { name: "Open the chat" }).click();
  await expect(alex).toHaveURL(/\/chat\?setup=1$/);
  await alex.getByTestId("setup-prompt").filter({ hasText: QUESTION }).click();
  await alex.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(alex.getByRole("heading", { name: "The chat can't answer right now" })).toBeVisible();
  await alex.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(alex).toHaveURL(/\/overview$/);

  expect((await read(alex, "/api/auth/me")).setup.done).toBe(true);
  const accounts: Named[] = await read(alex, "/api/accounts");
  expect(accounts.map((a) => a.name)).toEqual(["Savings"]);
  alexSavings = accounts[0].id;
  expect(await read(alex, "/api/transactions")).toHaveLength(1);
  expect((await read(alex, "/api/platforms")).map((p: Named) => p.name)).toEqual(["Broker A"]);
  const held = (await read(alex, "/api/net-worth")).investment_groups.flatMap((g: { holdings: { ticker: string }[] }) => g.holdings);
  expect(held.map((h: { ticker: string }) => h.ticker)).toEqual(["ABC"]);
  expect(await read(alex, "/api/proposals?status=pending")).toEqual([]);
});

test("neither person can see or touch the other's private rows", async () => {
  const pairs = [
    { me: alex, mine: [alexSavings], theirs: [adminShared, adminPrivate], platforms: ["Broker A"] },
    { me: admin, mine: [adminPrivate, adminShared], theirs: [alexSavings], platforms: ["Admin Broker"] },
  ];
  // Each side's record ids, read by their owner first.
  const records = new Map<Page, number[]>();
  for (const { me } of pairs) records.set(me, (await read(me, "/api/transactions")).map((t: Tx) => t.id));

  for (const { me, mine, theirs, platforms } of pairs) {
    expect((await read(me, "/api/accounts")).map((a: Named) => a.id).sort()).toEqual([...mine].sort());
    expect((await read(me, "/api/transactions")).map((t: Tx) => t.account_id).filter((id: number) => !mine.includes(id))).toEqual([]);
    expect((await read(me, "/api/platforms")).map((p: Named) => p.name)).toEqual(platforms);
    for (const id of theirs) {
      expect((await me.request.put(`/api/accounts/${id}`, { data: { name: "Taken" } })).status()).toBe(404);
      expect((await me.request.delete(`/api/accounts/${id}`)).status()).toBe(404);
      expect((await me.request.get(`/api/accounts/${id}/members`)).status()).toBe(404);
    }
    const other = pairs.find((p) => p.me !== me)!.me;
    const notMine = records.get(other)!;
    expect(notMine.length).toBeGreaterThan(0);
    for (const id of notMine) {
      expect((await me.request.put(`/api/transactions/${id}`, { data: { merchant: "Taken" } })).status()).toBe(404);
      expect((await me.request.delete(`/api/transactions/${id}`)).status()).toBe(404);
    }
  }
});

test("a shared account's proposal reaches both Inboxes, and the first approval wins", async ({ request }) => {
  await admin.goto("/settings");
  await admin.getByRole("button", { name: "Account options: Household Bills" }).click();
  await admin.getByRole("menuitem", { name: "Share account" }).click();
  const share = admin.getByRole("dialog", { name: "Sharing for Household Bills" });
  await share.getByLabel("Add someone").selectOption({ label: "alex" });
  await share.getByRole("button", { name: "Share account", exact: true }).click();
  await expect(share.getByText("Shared with alex.")).toBeVisible();

  // The share opens that one account and nothing else.
  expect((await read(alex, "/api/accounts")).map((a: Named) => a.name)).toEqual(["Household Bills", "Savings"]);
  const seen: Tx[] = await read(alex, "/api/transactions");
  expect(seen.filter((t) => t.account_id === adminPrivate)).toEqual([]);

  const shared = await propose(request, "Household Bills", "Shared lunch", -35000);
  const own = await propose(request, "Admin Private", "Private lunch", -42000);

  const pending = async (page: Page) => (await read(page, "/api/proposals?status=pending")).map((p: { id: string }) => p.id).sort();
  expect(await pending(admin)).toEqual([shared, own].sort());
  expect(await pending(alex)).toEqual([shared]);
  expect((await alex.request.post(`/api/proposals/${own}/approve`, { headers: INBOX_SURFACE_HEADER })).status()).toBe(404);
  expect((await alex.request.post(`/api/proposals/${own}/reject`, { headers: INBOX_SURFACE_HEADER })).status()).toBe(404);

  await admin.goto("/inbox");
  const adminCard = admin.getByRole("article", { name: /to Household Bills$/ });
  await expect(adminCard).toBeVisible();
  await expect(admin.getByRole("article", { name: /to Admin Private$/ })).toBeVisible();
  // Keep the admin's Inbox on this list, so the card is still there after alex decides.
  const list = /\/api\/proposals\?status=pending$/;
  const before = await admin.request.get("/api/proposals?status=pending", { headers: INBOX_SURFACE_HEADER });
  await admin.route(list, (route) => route.fulfill({ response: before }));

  await alex.goto("/inbox");
  const alexCard = alex.getByRole("article", { name: /to Household Bills$/ });
  await expect(alexCard).toBeVisible();
  await expect(alex.getByRole("article")).toHaveCount(1);
  await alexCard.getByRole("button", { name: /^Approve/ }).click();
  await expect(alex.locator(`#inbox-status-${shared}`)).toContainText("✓ Approved");

  await adminCard.getByRole("button", { name: /^Approve/ }).click();
  await expect(admin.locator(`#inbox-status-${shared}`)).toContainText("Approved by alex");
  await admin.unroute(list);

  for (const page of [admin, alex]) {
    const rows: Tx[] = await read(page, `/api/transactions?account_id=${adminShared}`);
    expect(rows.filter((t) => t.merchant === "Shared lunch")).toHaveLength(1);
  }
  expect(await pending(admin)).toEqual([own]);
});

test("signing out ends one session, and the next person on that browser sees nothing of the first", async ({ request }) => {
  const token = (await alexContext.cookies()).find((c) => c.name === "monai_session")!.value;
  const alive = () =>
    request.get(`${BACKEND}/auth/me`, { headers: { MONAI_API_KEY: process.env.MONAI_API_KEY!, "X-Monai-Session": token } });
  expect((await alive()).status()).toBe(200);

  await alex.goto("/overview");
  await alex.locator(".app-sidebar").getByRole("button", { name: "Sign out" }).click();
  await expect(alex).toHaveURL(/\/login\?out=1$/);
  expect((await alive()).status()).toBe(401);
  await alex.goto("/overview");
  await expect(alex).toHaveURL(/\/login\?next=/);
  expect((await read(admin, "/api/auth/me")).username).toBe("admin");

  await alex.getByLabel("Username").fill("admin");
  await alex.getByLabel("Password").fill(adminPassword);
  await alex.getByRole("button", { name: "Sign in" }).click();
  await expect(alex).not.toHaveURL(/\/login/);
  expect((await read(alex, "/api/auth/me")).username).toBe("admin");
  expect((await read(alex, "/api/accounts")).map((a: Named) => a.name)).toEqual(["Admin Private", "Household Bills"]);
  expect((await read(alex, "/api/platforms")).map((p: Named) => p.name)).toEqual(["Admin Broker"]);
  expect(await read(alex, "/api/threads")).toEqual([]);

  await alex.goto("/settings");
  await expect(alex.getByText("Admin Private").first()).toBeVisible();
  await expect(alex.locator("body")).not.toContainText("Savings");
  await alex.goto("/chat");
  await expect(alex.getByLabel("Ask monai a question")).toBeVisible();
  await expect(alex.locator("body")).not.toContainText(QUESTION);
});
