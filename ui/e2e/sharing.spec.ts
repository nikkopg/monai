import { test, expect, type Page } from "@playwright/test";

// ---------------------------------------------------------------------------
// Phase 49 plan 08 — sharing from Settings (SHARE-01, SHARE-03, SHARE-04,
// SHARE-06, SHARE-07). Every /api call this page makes is route-mocked and
// every write is answered by the test, so nothing reaches a real backend.
// Synthetic people (alex, sam, riley) and accounts (Household Bills, Joint
// Savings, Family Fund); round amounts.
// ---------------------------------------------------------------------------

type Mock = {
  me: string;
  people: { id: number; username: string }[];
  accounts: Record<string, unknown>[]; // GET /accounts rows (shared-with fields)
  members: Record<number, { owner: { id: number; username: string }; members: { id: number; username: string; is_active?: boolean }[] }>;
  previewDelayMs: Record<string, number>;
  previewRecords: Record<string, number>;
  previewStatus: number; // 200 or a failure
  postStatus: number;
  postDetail: unknown;
  deleteStatus: number;
  deleteDetail: unknown;
  accountDeleteStatus: number;
  accountDeleteDetail: unknown;
  previews: string[];
  posts: Record<string, unknown>[];
  deletes: string[];
};

const alex = { id: 1, username: "alex" };
const sam = { id: 2, username: "sam" };
const riley = { id: 3, username: "riley" };

function owned(id: number, name: string, members: string[] = []) {
  return {
    id, name, type: "liquid", currency: "IDR",
    is_owner: true, owner_username: "alex", member_usernames: members,
  };
}

async function setup(page: Page, over: Partial<Mock> = {}) {
  const m: Mock = {
    me: "alex",
    people: [sam, riley],
    accounts: [owned(1, "Household Bills"), owned(2, "Joint Savings")],
    members: {},
    previewDelayMs: {},
    previewRecords: {},
    previewStatus: 200,
    postStatus: 201,
    postDetail: null,
    deleteStatus: 200,
    deleteDetail: null,
    accountDeleteStatus: 200,
    accountDeleteDetail: null,
    previews: [],
    posts: [],
    deletes: [],
    ...over,
  };
  const balances = () =>
    m.accounts.map((a) => ({ id: a.id, name: a.name, type: a.type, currency: a.currency, current_balance: 1200000 }));

  await page.route("**/api/categories*", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/cashflow/summary**", (r) => r.fulfill({ json: { accounts: balances() } }));
  await page.route("**/api/auth/me", (r) => r.fulfill({ json: { username: m.me, display_name: null, is_admin: false } }));
  await page.route("**/api/users/directory", (r) => r.fulfill({ json: m.people }));
  await page.route("**/api/accounts", (r) => r.fulfill({ json: m.accounts }));
  await page.route(/\/api\/accounts\/\d+$/, async (r) => {
    if (r.request().method() !== "DELETE") return r.fulfill({ status: 500, json: { detail: "blocked in test" } });
    m.deletes.push(r.request().url());
    if (m.accountDeleteStatus === 200) return r.fulfill({ json: { ok: true } });
    return r.fulfill({ status: m.accountDeleteStatus, json: { detail: m.accountDeleteDetail } });
  });
  await page.route(/\/api\/accounts\/(\d+)\/members$/, async (r) => {
    const id = Number(/accounts\/(\d+)\//.exec(r.request().url())![1]);
    const list = m.members[id] ?? { owner: alex, members: [] };
    if (r.request().method() === "GET") return r.fulfill({ json: list });
    const body = r.request().postDataJSON();
    m.posts.push(body);
    if (m.postStatus !== 201) return r.fulfill({ status: m.postStatus, json: { detail: m.postDetail } });
    const person = m.people.find((p) => p.id === body.user_id)!;
    m.members[id] = { owner: list.owner, members: [...list.members, person].sort((a, b) => a.username.localeCompare(b.username)) };
    return r.fulfill({ status: 201, json: m.members[id] });
  });
  await page.route(/\/api\/accounts\/(\d+)\/members\/preview/, async (r) => {
    const q = new URL(r.request().url()).searchParams;
    const who = q.get("user_id")!;
    const action = q.get("action")!;
    m.previews.push(`${who}:${action}`);
    await new Promise((res) => setTimeout(res, m.previewDelayMs[who] ?? 0));
    if (m.previewStatus !== 200) return r.fulfill({ status: m.previewStatus, json: { detail: "boom" } });
    return r.fulfill({
      json: {
        account_id: 1, currency: "IDR", balance: 1200000, balance_idr: 1200000,
        record_count: m.previewRecords[who] ?? 42,
        net_worth_change_idr: action === "add" ? 1200000 : -1200000,
      },
    });
  });
  await page.route(/\/api\/accounts\/(\d+)\/members\/\d+$/, async (r) => {
    m.deletes.push(r.request().url());
    const id = Number(/accounts\/(\d+)\//.exec(r.request().url())![1]);
    const who = Number(r.request().url().split("/").pop());
    if (m.deleteStatus !== 200) return r.fulfill({ status: m.deleteStatus, json: { detail: m.deleteDetail } });
    // A member leaving takes the account out of their list.
    if (m.accounts.find((a) => a.id === id)?.is_owner === false) {
      m.accounts = m.accounts.filter((a) => a.id !== id);
      return r.fulfill({ json: { status: "left" } });
    }
    const list = m.members[id] ?? { owner: alex, members: [] };
    m.members[id] = { owner: list.owner, members: list.members.filter((x) => x.id !== who) };
    return r.fulfill({ json: m.members[id] });
  });
  return m;
}

const menu = (page: Page, account: string) =>
  page.getByRole("button", { name: `Account options: ${account}`, exact: true }).click();

test.describe("owner shares and stops sharing (SHARE-01, SHARE-03, SHARE-07)", () => {
  test("share waits for the preview, then posts with no token", async ({ page }) => {
    const m = await setup(page, { previewDelayMs: { "2": 400 } });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Share account" }).click();

    const dialog = page.getByRole("dialog", { name: /Sharing for Household Bills/ });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("Not shared with anyone yet.")).toBeVisible();
    await expect(dialog.getByText("Owner", { exact: true })).toBeVisible();
    const share = dialog.getByRole("button", { name: "Share account", exact: true });
    await expect(share).toBeDisabled();
    await expect(dialog.getByLabel("Add someone")).toBeFocused();

    await dialog.getByLabel("Add someone").selectOption({ label: "sam" });
    await expect(dialog.getByText("Checking what this changes…")).toBeVisible();
    await expect(share).toBeDisabled();
    await expect(dialog.getByText("Adds Rp 1,200,000 to sam's net worth")).toBeVisible();
    await expect(dialog.getByText("42 records")).toBeVisible();
    await expect(dialog.getByText("Rp 1,200,000", { exact: true })).toBeVisible();
    await expect(dialog.getByText(/sam will be able to add, edit and delete records/)).toBeVisible();
    await expect(share).toBeEnabled();

    await share.click();
    await expect(dialog.getByRole("status")).toHaveText("Shared with sam.");
    expect(m.posts).toEqual([{ user_id: 2 }]); // no preview token, nothing else
    await expect(dialog.getByRole("button", { name: "Remove sam from Household Bills" })).toBeVisible();
    await expect(dialog.getByLabel("Add someone")).toHaveValue("");
    await expect(share).toBeDisabled();
    await expect(dialog.getByText("Checking what this changes…")).toHaveCount(0);
  });

  test("a refused share keeps the pick and says nothing was changed", async ({ page }) => {
    await setup(page, {
      postStatus: 422,
      postDetail: "Two accounts would end up with the same name. Rename one of them first",
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Share account" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    await dialog.getByLabel("Add someone").selectOption({ label: "sam" });
    await dialog.getByText("Adds Rp 1,200,000 to sam's net worth").waitFor();
    await dialog.getByRole("button", { name: "Share account", exact: true }).click();

    await expect(dialog.getByRole("alert")).toHaveText(
      "Couldn't share: Two accounts would end up with the same name. Rename one of them first. Nothing was changed."
    );
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Add someone")).toHaveValue("2");
    await expect(dialog.getByRole("button", { name: "Share account", exact: true })).toBeEnabled();
  });

  test("a newer pick discards an older preview", async ({ page }) => {
    await setup(page, { previewDelayMs: { "2": 700 }, previewRecords: { "2": 7, "3": 3 } });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Share account" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    const pick = dialog.getByLabel("Add someone");
    await pick.selectOption({ label: "sam" });
    await pick.selectOption({ label: "riley" });
    await expect(dialog.getByText("Adds Rp 1,200,000 to riley's net worth")).toBeVisible();
    await expect(dialog.getByText("3 records")).toBeVisible();
    await page.waitForTimeout(1000); // sam's slow answer has arrived by now
    await expect(dialog.getByText("3 records")).toBeVisible();
    await expect(dialog.getByText("7 records")).toHaveCount(0);
    await expect(dialog.getByText(/sam's net worth/)).toHaveCount(0);

    await pick.selectOption({ label: "Choose a person" });
    await expect(dialog.getByText("3 records")).toHaveCount(0);
    await expect(dialog.getByRole("button", { name: "Share account", exact: true })).toBeDisabled();
  });

  test("a failed preview keeps Share disabled and Try again recovers", async ({ page }) => {
    const m = await setup(page, { previewStatus: 500 });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Share account" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    await dialog.getByLabel("Add someone").selectOption({ label: "sam" });
    await expect(dialog.getByRole("alert")).toContainText("Couldn't work out what this changes. Try again.");
    const share = dialog.getByRole("button", { name: "Share account", exact: true });
    await expect(share).toBeDisabled();

    m.previewStatus = 200;
    await dialog.getByRole("button", { name: "Try again" }).click();
    await expect(dialog.getByText("Adds Rp 1,200,000 to sam's net worth")).toBeVisible();
    await expect(share).toBeEnabled();
  });

  test("Remove sam asks first, waits for its preview, then stops sharing", async ({ page }) => {
    const m = await setup(page, {
      accounts: [owned(1, "Household Bills", ["sam"]), owned(2, "Joint Savings")],
      members: { 1: { owner: alex, members: [sam] } },
      previewDelayMs: { "2": 500 },
    });
    await page.goto("/settings");
    await expect(page.getByText("Shared with sam")).toBeVisible();
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Manage sharing" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    await dialog.getByRole("button", { name: "Remove sam from Household Bills" }).click();

    const stop = page.getByRole("dialog", { name: "Stop sharing Household Bills with sam?" });
    const confirm = stop.getByRole("button", { name: "Stop sharing", exact: true });
    await expect(confirm).toBeDisabled();
    await expect(stop.getByText("Checking what this changes…")).toBeVisible();
    await expect(
      stop.getByText(
        "Takes Rp 1,200,000 off sam's net worth, and Household Bills disappears from sam's net-worth trend for every month."
      )
    ).toBeVisible();
    await expect(stop.getByText("Records sam added stay in the account.")).toBeVisible();
    await expect(confirm).toBeEnabled();
    expect(m.previews).toContain("2:remove");

    await confirm.click();
    await expect(stop).toHaveCount(0);
    await expect(dialog.getByRole("status")).toHaveText("Stopped sharing with sam.");
    await expect(dialog.getByRole("button", { name: "Remove sam from Household Bills" })).toHaveCount(0);
    await expect(dialog.getByLabel("Add someone")).toBeFocused();
    expect(m.deletes.some((u) => u.endsWith("/api/accounts/1/members/2"))).toBe(true);
  });

  test("a refused removal keeps the dialog open with the reason", async ({ page }) => {
    await setup(page, {
      accounts: [owned(1, "Household Bills", ["sam"])],
      members: { 1: { owner: alex, members: [sam] } },
      deleteStatus: 422,
      deleteDetail: "sam still pays a bond coupon into this account. Ask sam to change the coupon account first",
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Manage sharing" }).click();
    await page.getByRole("button", { name: "Remove sam from Household Bills" }).click();
    const stop = page.getByRole("dialog", { name: /Stop sharing/ });
    await stop.getByRole("button", { name: "Stop sharing", exact: true }).click();
    await expect(stop.getByRole("alert")).toHaveText(
      "Couldn't stop sharing: sam still pays a bond coupon into this account. Ask sam to change the coupon account first. Nothing was changed."
    );
    await expect(stop).toBeVisible();
  });
});

test.describe("the investment-trade refusal (WR-03)", () => {
  test("the owner's stop-sharing dialog reads the trade-lock detail", async ({ page }) => {
    await setup(page, {
      accounts: [owned(1, "Household Bills", ["sam"])],
      members: { 1: { owner: alex, members: [sam] } },
      deleteStatus: 422,
      deleteDetail: "sam has investment trades that were paid from this account. Ask sam to delete them first",
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Manage sharing" }).click();
    await page.getByRole("button", { name: "Remove sam from Household Bills" }).click();
    const stop = page.getByRole("dialog", { name: /Stop sharing/ });
    await stop.getByRole("button", { name: "Stop sharing", exact: true }).click();
    await expect(stop.getByRole("alert")).toHaveText(
      "Couldn't stop sharing: sam has investment trades that were paid from this account. Ask sam to delete them first. Nothing was changed."
    );
    await expect(stop).toBeVisible();
  });
});

test.describe("who can share, and with whom", () => {
  test("nobody else on this monai: no Share account item", async ({ page }) => {
    await setup(page, { people: [] });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await expect(page.getByRole("menuitem")).toHaveText(["Edit", "Adjust balance", "Delete"]);
  });

  test("everyone already has access", async ({ page }) => {
    await setup(page, {
      people: [sam],
      accounts: [owned(1, "Household Bills", ["sam"])],
      members: { 1: { owner: alex, members: [sam] } },
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Manage sharing" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    await expect(dialog.getByText("Everyone on this monai already has access.")).toBeVisible();
    await expect(dialog.getByLabel("Add someone")).toHaveCount(0);
  });

  test("account rows say who they are shared with", async ({ page }) => {
    await setup(page, {
      accounts: [
        owned(1, "Household Bills", ["sam", "riley"]),
        owned(2, "Joint Savings", ["a", "b", "c", "d", "e"]),
        owned(3, "Family Fund"),
      ],
    });
    await page.goto("/settings");
    const rowOf = (n: string) => page.locator("tr", { hasText: n });
    await expect(rowOf("Household Bills")).toContainText("Shared with sam, riley");
    await expect(rowOf("Joint Savings")).toContainText("Shared with a, b, c and 2 others");
    await expect(rowOf("Joint Savings").getByText(/Shared with/)).toHaveAttribute("title", "a, b, c, d, e");
    await expect(rowOf("Family Fund")).not.toContainText("Shared with");
  });
});

test.describe("a deactivated member stays visible (D-13)", () => {
  test("the account line and the share dialog mark them inactive", async ({ page }) => {
    await setup(page, {
      accounts: [{ ...owned(1, "Household Bills", ["riley", "sam"]), inactive_member_usernames: ["sam"] }],
      members: { 1: { owner: alex, members: [riley, { ...sam, is_active: false }] } },
    });
    await page.goto("/settings");
    await expect(page.locator("tr", { hasText: "Household Bills" })).toContainText("Shared with riley, sam (inactive)");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Manage sharing" }).click();
    const dialog = page.getByRole("dialog", { name: /Sharing for/ });
    await expect(dialog.getByText("Inactive", { exact: true })).toHaveCount(1);
    await expect(dialog.getByRole("button", { name: "Remove sam from Household Bills" })).toBeVisible();
  });
});

test.describe("a member leaves (SHARE-04)", () => {
  const sharedWithMe = () => ({
    me: "sam",
    accounts: [
      { id: 1, name: "Household Bills", type: "liquid", currency: "IDR", is_owner: false, owner_username: "alex", member_usernames: ["riley", "sam"] },
    ],
    members: { 1: { owner: alex, members: [riley, sam] } },
  });

  test("the row says who owns it and the menu is the member's", async ({ page }) => {
    await setup(page, sharedWithMe());
    await page.goto("/settings");
    await expect(page.locator("tr", { hasText: "Household Bills" })).toContainText("Owned by alex. Also shared with riley");
    await menu(page, "Household Bills");
    await expect(page.getByRole("menuitem")).toHaveText(["Adjust balance", "Leave account"]);
  });

  test("a refusal keeps the dialog open, then leaving removes the row", async ({ page }) => {
    const m = await setup(page, {
      ...sharedWithMe(),
      deleteStatus: 422,
      deleteDetail: "one of your holdings pays its coupon into this account. Change the coupon account first",
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Leave account" }).click();

    const dialog = page.getByRole("dialog", { name: "Leave Household Bills?" });
    await expect(dialog).toContainText(
      "It takes Rp 1,200,000 off your net worth and disappears from your net-worth trend for every month."
    );
    await expect(dialog).toContainText("Records you added stay in the account. To come back, ask alex.");
    expect(m.previews).toEqual([]); // a member's dialog makes no preview call (D-08)
    await dialog.getByRole("button", { name: "Leave account", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText(
      "Couldn't leave: one of your holdings pays its coupon into this account. Change the coupon account first. Nothing was changed."
    );
    await expect(dialog).toBeVisible();

    m.deleteStatus = 200;
    await dialog.getByRole("button", { name: "Leave account", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.locator("tr", { hasText: "Household Bills" })).toHaveCount(0);
    expect(m.deletes.pop()).toMatch(/\/api\/accounts\/1\/members\/2$/); // sam's own id
  });

  test("a refused leave reads the trade-lock detail and the dialog stays open (WR-03)", async ({ page }) => {
    await setup(page, {
      ...sharedWithMe(),
      deleteStatus: 422,
      deleteDetail: "One of your investment trades was paid from this account. Delete it first",
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Leave account" }).click();
    const dialog = page.getByRole("dialog", { name: "Leave Household Bills?" });
    await dialog.getByRole("button", { name: "Leave account", exact: true }).click();
    await expect(dialog.getByRole("alert")).toHaveText(
      "Couldn't leave: One of your investment trades was paid from this account. Delete it first. Nothing was changed."
    );
    await expect(dialog).toBeVisible();
  });

  test("an account that is gone says so", async ({ page }) => {
    await setup(page, { ...sharedWithMe(), deleteStatus: 404, deleteDetail: "Not found" });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    await page.getByRole("menuitem", { name: "Leave account" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Leave account", exact: true }).click();
    await expect(page.getByRole("alert").filter({ hasText: "isn't available any more" })).toHaveText(
      "That account isn't available any more. The list has been refreshed."
    );
    await expect(page.getByRole("dialog")).toHaveCount(0);
  });
});

test.describe("owner delete refusals (D-12, D-05)", () => {
  test("Delete is locked while the account has members", async ({ page }) => {
    const m = await setup(page, {
      accounts: [owned(1, "Household Bills", ["sam"]), owned(2, "Joint Savings")],
    });
    await page.goto("/settings");
    await menu(page, "Household Bills");
    const del = page.getByRole("menuitem", { name: "Delete" });
    await expect(del).toHaveAttribute("aria-disabled", "true");
    await expect(del).toHaveAttribute("title", "Stop sharing it first");
    await del.click({ force: true });
    await expect(page.getByRole("dialog")).toHaveCount(0);
    expect(m.deletes).toEqual([]);
  });

  test("a plain 422 reads inline and never opens the reassign dialog", async ({ page }) => {
    await setup(page, {
      accountDeleteStatus: 422,
      accountDeleteDetail: "This account is shared with other people. Stop sharing it first",
    });
    await page.goto("/settings");
    await menu(page, "Joint Savings");
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("button", { name: "Delete account" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Couldn't delete:" })).toHaveText(
      "Couldn't delete: This account is shared with other people. Stop sharing it first. Nothing was changed."
    );
    await expect(page.getByLabel("Destination account", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("dialog")).toHaveCount(0);
  });

  test("the records-use-this-account 422 still opens the reassign dialog", async ({ page }) => {
    await setup(page, { accountDeleteStatus: 422, accountDeleteDetail: { affected_count: 3 } });
    await page.goto("/settings");
    await menu(page, "Joint Savings");
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("button", { name: "Delete account" }).click();
    await expect(page.getByRole("dialog")).toContainText("3 transactions use this account");
    await expect(page.getByLabel("Destination account", { exact: true })).toBeVisible();
  });

  test("a 404 on delete says the account is gone", async ({ page }) => {
    await setup(page, { accountDeleteStatus: 404, accountDeleteDetail: "Not found" });
    await page.goto("/settings");
    await menu(page, "Joint Savings");
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("button", { name: "Delete account" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "isn't available any more" })).toHaveText(
      "That account isn't available any more. The list has been refreshed."
    );
  });
});

test("the share dialog fits a 375px phone", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 667 });
  await setup(page, { accounts: [owned(1, "Household Bills", ["sam"])], members: { 1: { owner: alex, members: [sam] } } });
  await page.goto("/settings");
  await menu(page, "Household Bills");
  await page.getByRole("menuitem", { name: "Manage sharing" }).click();
  const dialog = page.getByRole("dialog", { name: /Sharing for/ });
  await dialog.getByLabel("Add someone").selectOption({ label: "riley" });
  await dialog.getByText("Adds Rp 1,200,000 to riley's net worth").waitFor();

  const card = (await dialog.locator("> div").boundingBox())!;
  expect(card.x).toBeGreaterThanOrEqual(16);
  expect(card.x + card.width).toBeLessThanOrEqual(375 - 16);
  expect(card.y + card.height).toBeLessThanOrEqual(667 - 16);
  const pick = (await dialog.getByLabel("Add someone").boundingBox())!;
  expect(pick.height).toBeGreaterThanOrEqual(44);
  const close = (await dialog.getByRole("button", { name: "Close sharing" }).boundingBox())!;
  const share = (await dialog.getByRole("button", { name: "Share account", exact: true }).boundingBox())!;
  expect(Math.abs(close.y - share.y)).toBeLessThan(8); // one footer row
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
