// Settings "People" card e2e (phase 51, plan 07): users list, one-click invite with a
// shown-once link, reset links, deactivate / reactivate, pending invites and revoke.
// Every API is mocked; names are synthetic and dates are in 1995 (public repo).
import { test, expect, type Page } from "@playwright/test";

test.use({ timezoneId: "UTC", locale: "en-GB" });

const TOKEN = "zz-synthetic-token-0001-abcdef";
const RESET_TOKEN = "zz-synthetic-reset-0002-ghijkl";

type U = { id: number; username: string; display_name: string | null; is_admin: boolean; is_active: boolean; created_at: string; last_login_at: string | null };
const user = (id: number, username: string, o: Partial<U> = {}): U => ({
  id, username, display_name: null, is_admin: false, is_active: true,
  created_at: "1995-01-02T09:00:00Z", last_login_at: "1995-03-03T14:05:00Z", ...o,
});
const ALEX = user(1, "alex", { is_admin: true, last_login_at: "1995-03-05T08:30:00Z" });
const SAM = user(2, "sam");
const RILEY = user(3, "riley", { last_login_at: null });
const JO = user(4, "jo", { is_active: false });
type Inv = { id: number; created_at: string; expires_at: string };
const inv = (id: number, created: string, expires: string): Inv => ({ id, created_at: created, expires_at: expires });

type Call = { method: string; path: string };
type Reply = { status?: number; json?: unknown };
type Mock = {
  users: U[]; invites: Inv[]; calls: Call[]; usersStatus: number;
  // the server's activity log (newest first); a deactivate adds a row. Mount may fetch twice (dev strict mode).
  activity: { at: string; sentence: string }[]; activityStatus: number; activityGets: number;
  categories: unknown[]; meDelayMs: number;
  q: { create: Reply[]; reset: Reply[]; deactivate: Reply[]; reactivate: Reply[]; revoke: Reply[] };
};

/** Keeps every request off the live backend, then mocks /api/auth/me and /api/admin/*. */
async function boot(page: Page, init: Partial<Mock> = {}, isAdmin = true): Promise<Mock> {
  const m: Mock = {
    users: [ALEX, SAM, RILEY, JO], invites: [], calls: [], usersStatus: 200, activity: [], activityStatus: 200, activityGets: 0,
    categories: [], meDelayMs: 0,
    q: { create: [], reset: [], deactivate: [], reactivate: [], revoke: [] }, ...init,
  };
  await page.route("**/api/**", (r) => r.fulfill({ status: 503, json: { detail: "mocked" } }));
  await page.route("**/api/auth/me", async (r) => {
    if (m.meDelayMs) await new Promise((res) => setTimeout(res, m.meDelayMs));
    return r.fulfill({ json: { username: isAdmin ? "alex" : "sam", display_name: null, is_admin: isAdmin } });
  });
  // the server nulls the two admin-only fields for a non-admin (D-18)
  await page.route("**/api/settings", (r) =>
    r.fulfill({ json: { llm_model: isAdmin ? "zz-model" : null, base_currency: "IDR", price_data_source: isAdmin ? "coingecko" : null } }));
  await page.route("**/api/categories", (r) => r.fulfill({ json: m.categories }));
  await page.route("**/api/admin/users", (r) =>
    m.usersStatus === 200 ? r.fulfill({ json: m.users }) : r.fulfill({ status: m.usersStatus, json: { detail: "boom" } }));
  await page.route("**/api/admin/activity", (r) => {
    m.activityGets++;
    return m.activityStatus === 200 ? r.fulfill({ json: m.activity }) : r.fulfill({ status: m.activityStatus, json: { detail: "boom" } });
  });
  await page.route("**/api/admin/invites", (r) => {
    if (r.request().method() === "GET") return r.fulfill({ json: m.invites });
    m.calls.push({ method: "POST", path: "/api/admin/invites" });
    const next = m.q.create.shift();
    if (next?.status && next.status !== 200) return r.fulfill({ status: next.status, json: next.json ?? {} });
    const row = inv(900 + m.invites.length, "1995-04-01T10:00:00Z", "1995-04-04T10:00:00Z");
    m.invites = [row, ...m.invites];
    return r.fulfill({ json: { ...row, token: TOKEN } });
  });
  await page.route("**/api/admin/invites/*", (r) => {
    const id = Number(new URL(r.request().url()).pathname.split("/").pop());
    m.calls.push({ method: r.request().method(), path: new URL(r.request().url()).pathname });
    const next = m.q.revoke.shift();
    if (next?.status && next.status !== 204) {
      if (next.status === 404) m.invites = m.invites.filter((i) => i.id !== id);
      return r.fulfill({ status: next.status, json: next.json ?? { detail: "nope" } });
    }
    m.invites = m.invites.filter((i) => i.id !== id);
    return r.fulfill({ status: 204 });
  });
  await page.route("**/api/admin/users/*/*", (r) => {
    const parts = new URL(r.request().url()).pathname.split("/");
    const [id, action] = [Number(parts[4]), parts[5]];
    m.calls.push({ method: r.request().method(), path: new URL(r.request().url()).pathname });
    const target = m.users.find((u) => u.id === id)!;
    if (action === "reset-link") {
      const next = m.q.reset.shift();
      if (next?.status && next.status !== 200) return r.fulfill({ status: next.status, json: next.json ?? {} });
      return r.fulfill({ json: { token: RESET_TOKEN, expires_at: "1995-04-02T10:00:00Z", username: target.username } });
    }
    const key = action === "deactivate" ? "deactivate" : "reactivate";
    const next = m.q[key].shift();
    if (next?.status && next.status !== 200) return r.fulfill({ status: next.status, json: next.json ?? {} });
    const row = { ...target, is_active: action === "reactivate" };
    m.activity = [{ at: "1995-03-06T09:00:00Z", sentence: `alex ${action}d ${target.username}` }, ...m.activity];
    m.users = m.users.map((u) => (u.id === id ? row : u));
    return r.fulfill({ json: row });
  });
  await page.goto("/settings");
  return m;
}

const rowOf = (page: Page, username: string) => page.locator(`[data-testid="people-row"][data-user="${username}"]`);
const card = (page: Page) => page.getByTestId("people-card");
const status = (page: Page) => page.getByTestId("people-status");

test.describe("/settings People card", () => {
  test("a non-admin gets no card, heading or placeholder (ADMIN-05)", async ({ page }) => {
    await boot(page, {}, false);
    await expect(page.getByText("Password", { exact: false }).first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "People" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Invite someone" })).toHaveCount(0);
  });

  test("lists admin, active, never-signed-in and inactive people with chips and buttons", async ({ page }) => {
    await boot(page);
    await expect(page.getByRole("heading", { name: "People" })).toBeVisible();
    const alex = rowOf(page, "alex");
    await expect(alex.getByTestId("people-chip")).toHaveText("Admin");
    await expect(alex.getByRole("button")).toHaveCount(0);
    const sam = rowOf(page, "sam");
    await expect(sam.getByTestId("people-chip")).toHaveText("Active");
    await expect(sam).toContainText("sam · Last signed in 3 Mar 1995, 14:05");
    await expect(rowOf(page, "riley")).toContainText("riley · Hasn't signed in yet");
    const jo = rowOf(page, "jo");
    await expect(jo.getByTestId("people-chip")).toHaveText("Inactive");
    // the admin row sorts first
    await expect(page.getByTestId("people-row").first()).toHaveAttribute("data-user", "alex");
  });

  test("only the admin: the nobody-else line shows", async ({ page }) => {
    await boot(page, { users: [ALEX] });
    await expect(page.getByText("Nobody else has joined yet. Choose Invite someone to send a link.")).toBeVisible();
  });

  test("a failed load says why and Try again recovers", async ({ page }) => {
    const m = await boot(page, { usersStatus: 500 });
    await expect(card(page).getByRole("alert")).toContainText("Couldn't load people: boom.");
    m.usersStatus = 200;
    await card(page).getByRole("button", { name: "Try again" }).click();
    await expect(rowOf(page, "sam")).toBeVisible();
  });

  test("Invite someone shows the link once; Done clears the token everywhere", async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const m = await boot(page);
    await page.getByRole("button", { name: "Invite someone" }).click();
    const panel = page.getByRole("group", { name: "Invite link" });
    await expect(panel).toBeVisible();
    const field = panel.getByRole("textbox", { name: "Invite link" });
    const origin = new URL(page.url()).origin;
    await expect(field).toHaveValue(`${origin}/invite/${TOKEN}`);
    await expect(field).toBeFocused();
    await expect(panel).toContainText("You won't see this link again after you close this.");
    expect(m.calls.filter((c) => c.method === "POST")).toHaveLength(1);
    await expect(page.getByRole("button", { name: "Invite someone" })).toHaveCount(0);

    await panel.getByRole("button", { name: "Copy link" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Link copied." })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(`${origin}/invite/${TOKEN}`);
    await panel.getByRole("button", { name: "Done" }).click();

    await expect(panel).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Invite someone" })).toBeFocused();
    expect(await page.content()).not.toContain(TOKEN);
    expect(page.url()).not.toContain(TOKEN);
    expect(await page.evaluate(() => JSON.stringify(localStorage) + JSON.stringify(sessionStorage))).not.toContain(TOKEN);
  });

  test("a failed invite says nothing was changed and leaves the button", async ({ page }) => {
    await boot(page, { q: { create: [{ status: 422, json: { detail: "too many open invites" } }], reset: [], deactivate: [], reactivate: [], revoke: [] } });
    await page.getByRole("button", { name: "Invite someone" }).click();
    await expect(card(page).getByRole("alert")).toHaveText("Couldn't make the invite: too many open invites. Nothing was changed.");
    await expect(card(page).getByRole("group")).toHaveCount(0);
  });

  test("Reset link opens the same panel, locks the other Reset buttons and returns focus on close", async ({ page }) => {
    const m = await boot(page);
    await page.getByRole("button", { name: "Reset link for sam" }).click();
    const panel = page.getByRole("group", { name: "Reset link for sam" });
    const origin = new URL(page.url()).origin;
    await expect(panel.getByRole("textbox", { name: "Reset link for sam" })).toHaveValue(`${origin}/reset/${RESET_TOKEN}`);
    await expect(panel).toContainText("It works once and expires in 24 hours.");
    expect(m.calls.map((c) => c.path)).toContain("/api/admin/users/2/reset-link");
    const other = page.getByRole("button", { name: "Reset link for riley" });
    await expect(other).toBeDisabled();
    await expect(other).toHaveAttribute("title", "Close the link above first");
    await expect(rowOf(page, "alex").getByRole("button")).toHaveCount(0);

    await panel.getByRole("button", { name: "Close without copying" }).click();
    await expect(page.getByRole("button", { name: "Reset link for sam" })).toBeFocused();
    await expect(other).toBeEnabled();
    expect(await page.content()).not.toContain(RESET_TOKEN);
  });

  test("Deactivate asks first; confirming flips the row, focuses Reactivate and closes sam's reset panel", async ({ page }) => {
    const m = await boot(page);
    await page.getByRole("button", { name: "Reset link for sam" }).click();
    await expect(page.getByRole("group", { name: "Reset link for sam" })).toBeVisible();
    await page.getByRole("button", { name: "Deactivate sam" }).click();
    const dialog = page.getByRole("dialog", { name: "Deactivate sam?" });
    await expect(dialog).toContainText("sam is signed out on every device and can't sign in until you reactivate them.");
    await expect(dialog.getByRole("button", { name: "Keep active" })).toBeFocused();
    await dialog.getByRole("button", { name: "Deactivate", exact: true }).click();

    await expect(dialog).toHaveCount(0);
    expect(m.calls.filter((c) => c.path.endsWith("/deactivate"))).toHaveLength(1);
    await expect(rowOf(page, "sam").getByTestId("people-chip")).toHaveText("Inactive");
    await expect(page.getByRole("button", { name: "Reactivate sam" })).toBeFocused();
    await expect(page.getByRole("button", { name: "Reset link for sam" })).toHaveCount(0);
    await expect(status(page)).toHaveText("sam is deactivated.");
    await expect(card(page).getByRole("group")).toHaveCount(0);
  });

  test("Keep active sends nothing; a 422 keeps the dialog open with the reason", async ({ page }) => {
    const m = await boot(page, { q: { create: [], reset: [], deactivate: [{ status: 422, json: { detail: "The admin can't be deactivated" } }], reactivate: [], revoke: [] } });
    await page.getByRole("button", { name: "Deactivate sam" }).click();
    await page.getByRole("button", { name: "Keep active" }).click();
    expect(m.calls).toHaveLength(0);
    await page.getByRole("button", { name: "Deactivate sam" }).click();
    const dialog = page.getByRole("dialog", { name: "Deactivate sam?" });
    await dialog.getByRole("button", { name: "Deactivate", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Couldn't deactivate sam: The admin can't be deactivated. Nothing was changed.");
    await expect(rowOf(page, "sam").getByTestId("people-chip")).toHaveText("Active");
  });

  test("Reactivate flips at once, says so and focuses Reset link", async ({ page }) => {
    await boot(page);
    await page.getByRole("button", { name: "Reactivate jo" }).click();
    await expect(rowOf(page, "jo").getByTestId("people-chip")).toHaveText("Active");
    await expect(status(page)).toHaveText("jo is active again. They can sign in with their old password, or send them a reset link.");
    await expect(page.getByRole("button", { name: "Reset link for jo" })).toBeFocused();
  });

  test("a failed reactivate is said under the row", async ({ page }) => {
    await boot(page, { q: { create: [], reset: [], deactivate: [], reactivate: [{ status: 500, json: { detail: "boom" } }], revoke: [] } });
    await page.getByRole("button", { name: "Reactivate jo" }).click();
    await expect(rowOf(page, "jo").getByRole("alert")).toHaveText("Couldn't reactivate jo: boom. Nothing was changed.");
    await expect(rowOf(page, "jo").getByTestId("people-chip")).toHaveText("Inactive");
  });

  test("pending invites list newest first; Revoke removes one and moves focus on", async ({ page }) => {
    await boot(page, {
      invites: [
        inv(11, "1995-03-03T14:05:00Z", "1995-03-06T14:05:00Z"),
        inv(12, "1995-03-05T09:00:00Z", "1995-03-08T09:00:00Z"),
      ],
    });
    const rows = page.getByTestId("invite-row");
    await expect(rows.first()).toContainText("Created 5 Mar 1995, 09:00 · Expires 8 Mar 1995, 09:00");
    await expect(rows.nth(1)).toContainText("Created 3 Mar 1995, 14:05 · Expires 6 Mar 1995, 14:05");
    await page.getByRole("button", { name: "Revoke the invite created 5 Mar 1995, 09:00" }).click();
    await expect(rows).toHaveCount(1);
    await expect(status(page)).toHaveText("Invite revoked. Its link no longer works.");
    await expect(page.getByRole("button", { name: "Revoke the invite created 3 Mar 1995, 14:05" })).toBeFocused();
    await page.getByRole("button", { name: "Revoke the invite created 3 Mar 1995, 14:05" }).click();
    await expect(page.getByText("No pending invites. Choose Invite someone to make a link.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Invite someone" })).toBeFocused();
  });

  test("revoking an invite that was just used says so and refreshes the list", async ({ page }) => {
    await boot(page, {
      invites: [inv(11, "1995-03-03T14:05:00Z", "1995-03-06T14:05:00Z")],
      q: { create: [], reset: [], deactivate: [], reactivate: [], revoke: [{ status: 404 }] },
    });
    await page.getByRole("button", { name: "Revoke the invite created 3 Mar 1995, 14:05" }).click();
    await expect(status(page)).toHaveText("That invite was already used or has expired. The list has been refreshed.");
    await expect(page.getByTestId("invite-row")).toHaveCount(0);
  });

  test("a failed revoke says nothing was changed", async ({ page }) => {
    await boot(page, {
      invites: [inv(11, "1995-03-03T14:05:00Z", "1995-03-06T14:05:00Z")],
      q: { create: [], reset: [], deactivate: [], reactivate: [], revoke: [{ status: 500, json: { detail: "boom" } }] },
    });
    await page.getByRole("button", { name: "Revoke the invite created 3 Mar 1995, 14:05" }).click();
    await expect(page.getByTestId("invite-row").getByRole("alert")).toHaveText("Couldn't revoke the invite: boom. Nothing was changed.");
  });

  test("a clipboard that rejects selects the field and shows the keyboard line", async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", { value: { writeText: () => Promise.reject(new Error("denied")) }, configurable: true });
    });
    await boot(page);
    await page.getByRole("button", { name: "Invite someone" }).click();
    const panel = page.getByRole("group", { name: "Invite link" });
    await panel.getByRole("button", { name: "Copy link" }).click();
    await expect(panel.getByRole("alert")).toHaveText("Couldn't copy it automatically. The link is selected, so copy it with your keyboard.");
    await expect(panel.getByRole("textbox")).toBeFocused();
    await expect(panel.getByRole("button", { name: "Close without copying" })).toBeVisible();
  });
  test.describe("Activity card", () => {
    const at = (iso: string, sentence: string) => ({ at: iso, sentence });
    const log = (page: Page) => page.getByTestId("activity-card");

    test("shows dated sentences in the given order, after People", async ({ page }) => {
      await boot(page, {
        activity: [at("1995-03-05T08:30:00Z", "alex made an invite link"), at("1995-03-04T10:00:00Z", "sam joined with an invite link")],
      });
      await expect(page.getByRole("heading", { name: "Activity" })).toBeVisible();
      const rows = log(page).getByRole("listitem");
      await expect(rows).toHaveCount(2);
      await expect(rows.nth(0)).toContainText("5 Mar 1995, 08:30");
      await expect(rows.nth(0)).toContainText("alex made an invite link");
      await expect(rows.nth(1)).toContainText("sam joined with an invite link");
      const heads = await page.getByRole("heading", { level: 2 }).allTextContents();
      expect(heads.indexOf("Activity")).toBe(heads.indexOf("People") + 1);
    });

    test("an empty log says so", async ({ page }) => {
      await boot(page);
      await expect(log(page)).toContainText("Nothing has happened yet. Invites, reset links and sharing changes will show up here.");
      await expect(log(page).getByRole("listitem")).toHaveCount(0);
    });

    test("a failed load shows the error with Try again, which loads it", async ({ page }) => {
      const m = await boot(page, { activityStatus: 500, activity: [at("1995-03-05T08:30:00Z", "alex made an invite link")] });
      const alert = log(page).getByRole("alert");
      await expect(alert).toContainText("Couldn't load the activity: boom.");
      m.activityStatus = 200;
      await alert.getByRole("button", { name: "Try again" }).click();
      await expect(log(page).getByRole("listitem")).toHaveCount(1);
      await expect(log(page).getByRole("alert")).toHaveCount(0);
    });

    test("a People change refetches and replaces the list", async ({ page }) => {
      const m = await boot(page, { activity: [at("1995-03-05T08:30:00Z", "alex made an invite link")] });
      await expect(log(page).getByRole("listitem")).toHaveCount(1);
      const before = m.activityGets;
      await page.getByRole("button", { name: "Deactivate sam" }).click();
      await page.getByRole("dialog", { name: "Deactivate sam?" }).getByRole("button", { name: "Deactivate", exact: true }).click();
      await expect(log(page).getByRole("listitem")).toHaveCount(2);
      await expect(log(page).getByRole("listitem").first()).toContainText("alex deactivated sam");
      expect(m.activityGets).toBe(before + 1);
    });

    test("a non-admin gets no Activity card", async ({ page }) => {
      const m = await boot(page, {}, false);
      await expect(page.getByRole("heading", { name: "Password" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Activity" })).toHaveCount(0);
      expect(m.activityGets).toBe(0);
    });
  });
  test.describe("Settings by role", () => {
    const cat = (id: number, name: string, parent_id: number | null = null, children: unknown[] = []) => ({
      id, name, parent_id, kind: "expense", color: null, effective_color: null, icon: null, is_system: false, tx_count: 0, children,
    });
    // depth 0 > 1 > 2, so the leaf is at the add-subcategory limit
    const TREE = [cat(1, "ZZ Top", null, [cat(2, "ZZ Mid", 1, [cat(3, "ZZ Leaf", 2)])])];
    const NOTICE = "The admin has access to this server and its database, so the admin can technically read everything stored here. monai gives the admin no screen for reading anyone else's records.";
    const SUB_NON_ADMIN = "Add the categories you need. The admin renames, merges and deletes them.";
    const SUB_ADMIN = "Manage the category hierarchy used across cashflow and chat.";
    const h2 = (page: Page, name: string) => page.getByRole("heading", { level: 2, name, exact: true });

    test("a non-admin sees only their own cards and controls", async ({ page }) => {
      await boot(page, { categories: TREE }, false);
      await expect(h2(page, "Preferences")).toBeVisible();
      for (const name of ["Model", "People", "Activity", "External MCP servers"]) await expect(h2(page, name)).toHaveCount(0);
      await expect(page.getByText("Base currency")).toHaveCount(0);
      await expect(page.getByText("Price data source")).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Save Preferences" })).toHaveCount(0);
      await expect(page.getByText("Couldn't load settings")).toHaveCount(0);
      await expect(page.getByText(SUB_NON_ADMIN)).toBeVisible();
      await expect(page.getByRole("button", { name: "Add category" })).toBeVisible();
      await page.getByRole("button", { name: "Category options: ZZ Top", exact: true }).click();
      await expect(page.getByRole("menuitem")).toHaveText(["Add subcategory"]);
      await page.keyboard.press("Escape");
      await expect(page.getByRole("button", { name: "Category options: ZZ Leaf", exact: true })).toHaveCount(0);
    });

    test("the admin keeps Model, the admin Preferences fields and the full category menu", async ({ page }) => {
      await boot(page, { categories: TREE });
      for (const name of ["Model", "People", "Activity", "Preferences"]) await expect(h2(page, name)).toBeVisible();
      await expect(page.getByText("Base currency")).toBeVisible();
      await expect(page.getByText("Price data source")).toBeVisible();
      await expect(page.getByRole("button", { name: "Save Preferences" })).toBeVisible();
      await expect(page.getByText(SUB_ADMIN)).toBeVisible();
      await page.getByRole("button", { name: "Category options: ZZ Top", exact: true }).click();
      await expect(page.getByRole("menuitem")).toHaveText(["Add subcategory", "Edit", "Merge into…", "Delete"]);
    });

    for (const [who, isAdmin] of [["admin", true], ["non-admin", false]] as const) {
      test(`the SET-03 notice shows for the ${who}, after Password and before Preferences`, async ({ page }) => {
        await boot(page, {}, isAdmin);
        const note = page.getByText(NOTICE, { exact: true });
        await expect(note).toBeVisible();
        const y = async (loc: ReturnType<Page["locator"]>) => (await loc.boundingBox())!.y;
        expect(await y(h2(page, "Password"))).toBeLessThan(await y(note));
        expect(await y(note)).toBeLessThan(await y(h2(page, "Preferences")));
      });
    }

    test("nothing shows below the title until /api/auth/me answers", async ({ page }) => {
      await boot(page, { meDelayMs: 600 }, false);
      await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
      await expect(page.getByRole("heading", { level: 2 })).toHaveCount(0);
      await expect(h2(page, "Model")).toHaveCount(0);
      await expect(h2(page, "Preferences")).toBeVisible();
      await expect(h2(page, "Model")).toHaveCount(0);
    });
  });
});
