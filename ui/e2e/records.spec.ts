import { test, expect, type Page, type Route } from "@playwright/test";
import { fmtRowDate } from "../app/lib/inbox";

// ---------------------------------------------------------------------------
// Phase 17 Plan 02 — RED e2e spec for the Records ledger (REC-01/02/03/05).
//
// Route-mocked per cashflow-crud.spec.ts / platform-crud.spec.ts convention —
// no live backend. Locks the 17-UI-SPEC.md copy + endpoint contract that
// 17-04 (ui/app/records/page.tsx) must implement to turn these tests GREEN.
// RED now: /records route + page do not exist yet.
// ---------------------------------------------------------------------------

type FixtureTx = {
  id: number;
  date: string;
  amount: number;
  category: string | null;
  merchant: string | null;
  account_id: number | null;
  notes: string | null;
  is_transfer: boolean;
  transfer_pair_id: number | null;
  currency?: string;
  amount_idr?: number | null;
  fx_rate?: number | null;
  fx_rate_date?: string | null;
  created_by?: string | null;
  proposed_by?: string | null;
  trade_kind?: "buy" | "sell" | "coupon" | null;
  trade_locked?: boolean;
  counter_leg_hidden?: boolean;
};

const money = (n: number) => new Intl.NumberFormat("en-US").format(Math.round(n));
const signed = (n: number) =>
  new Intl.NumberFormat("en-US", { signDisplay: "always" }).format(Math.round(n));

// Noon on the LOCAL day: the page groups by the viewer's clock, so a UTC-day
// date read as "Yesterday" whenever the run fell before the UTC midnight
// (00:00-07:00 WIB). Local noon stays on the same calendar day in ISO for any
// zone within ±12h, so day labels still match.
function localNoon(daysAgo: number): Date {
  const d = new Date();
  d.setHours(12, 0, 0, 0);
  d.setDate(d.getDate() - daysAgo);
  return d;
}

function isoAt(daysAgo: number): string {
  return localNoon(daysAgo).toISOString();
}

function weekdayLabel(daysAgo: number): string {
  return localNoon(daysAgo).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

function accountsFixture() {
  return [
    { id: 1, name: "Cash" },
    { id: 2, name: "Bank" },
  ];
}

function categoriesFixture() {
  return [
    { id: 1, name: "Food & Drinks", is_system: false, children: [] },
    { id: 2, name: "Transport", is_system: false, children: [] },
    { id: 3, name: "Salary", is_system: false, children: [] },
    { id: 99, name: "Transfer", is_system: true, children: [] },
  ];
}

// Today: 1 normal expense (id 301) + 1 collapsed transfer pair (302/303,
// shared transfer_pair_id 555) — the pair must contribute ZERO to the daily
// net (17-UI-SPEC Component 3's locked rule).
// Yesterday: 1 normal income (304).
// 10 days ago: 1 Adjustment row (305, is_transfer=true but transfer_pair_id
// IS null — so it IS included in the daily net per the locked rule, unlike
// the transfer-pair legs) + 1 normal expense (306).
function transactionsFixture(): FixtureTx[] {
  return [
    {
      id: 301, date: isoAt(0), amount: -25000, category: "Food & Drinks",
      merchant: "Warung Sate", account_id: 1, notes: null,
      is_transfer: false, transfer_pair_id: null,
    },
    {
      id: 302, date: isoAt(0), amount: -100000, category: "Transfer",
      merchant: null, account_id: 1, notes: null,
      is_transfer: true, transfer_pair_id: 555,
    },
    {
      id: 303, date: isoAt(0), amount: 100000, category: "Transfer",
      merchant: null, account_id: 2, notes: null,
      is_transfer: true, transfer_pair_id: 555,
    },
    {
      id: 304, date: isoAt(1), amount: 50000, category: "Salary",
      merchant: "Employer", account_id: 2, notes: null,
      is_transfer: false, transfer_pair_id: null,
    },
    {
      id: 305, date: isoAt(10), amount: 200000, category: "Adjustment",
      merchant: null, account_id: 1, notes: null,
      is_transfer: true, transfer_pair_id: null,
    },
    {
      id: 306, date: isoAt(10), amount: -15000, category: "Transport",
      merchant: "Grab", account_id: 1, notes: null,
      is_transfer: false, transfer_pair_id: null,
    },
  ];
}

async function mockSupportRoutes(page: Page, accounts: unknown[] = accountsFixture()) {
  await page.route("**/api/accounts", async (route) => {
    if (route.request().method() !== "GET") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(accounts),
    });
  });
  await page.route("**/api/categories", async (route) => {
    if (route.request().method() !== "GET") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(categoriesFixture()),
    });
  });
}

async function mockRecords(
  page: Page,
  rows: FixtureTx[] = transactionsFixture(),
  accounts: unknown[] = accountsFixture()
) {
  await mockSupportRoutes(page, accounts);
  await page.route("**/api/transactions*", async (route) => {
    if (route.request().method() !== "GET") {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(rows),
    });
  });
}

test.describe("Records ledger — date-grouped, daily net (REC-01)", () => {
  test("day-group headers use the locked labels and the daily net excludes collapsed transfer-pair rows", async ({
    page,
  }) => {
    await mockRecords(page);
    await page.goto("/records");

    await expect(page.getByText("Today", { exact: true })).toBeVisible();
    await expect(page.getByText("Yesterday", { exact: true })).toBeVisible();
    await expect(page.getByText(weekdayLabel(10), { exact: true })).toBeVisible();

    // "Today": the transfer-pair legs (302/303) contribute zero — only the
    // -25000 expense counts.
    await expect(page.getByText(`Net ${signed(-25000)}`, { exact: true })).toBeVisible();
    // "Yesterday": a single +50000 income row.
    await expect(page.getByText(`Net ${signed(50000)}`, { exact: true })).toBeVisible();
    // 10-days-ago: Adjustment row (transfer_pair_id null -> INCLUDED) + a
    // -15000 expense = +185,000.
    await expect(page.getByText(`Net ${signed(185000)}`, { exact: true })).toBeVisible();
  });
});

test.describe("Records filter bar (REC-02)", () => {
  test("renders the locked fields/placeholders/defaults and refetches with the matching query param on change", async ({
    page,
  }) => {
    let lastUrl = "";
    await mockSupportRoutes(page);
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().method() !== "GET") {
        await route.fallback();
        return;
      }
      lastUrl = route.request().url();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(transactionsFixture()),
      });
    });

    await page.goto("/records");

    await expect(page.getByPlaceholder("Search merchant or notes…")).toBeVisible();
    // Native <option> elements are never "visible" per Playwright/browser
    // semantics while their parent <select> is closed (regardless of being
    // selected) — assert against the <select> itself via hasText instead of
    // the unrenderable <option> (Rule 3 test-authoring fix, 17-04).
    await expect(page.locator("select").filter({ hasText: "All accounts" })).toBeVisible();
    await expect(page.locator("select").filter({ hasText: "All categories" })).toBeVisible();
    await expect(page.locator("select").filter({ hasText: "All types" })).toBeVisible();
    await expect(page.getByPlaceholder("Min amount")).toBeVisible();
    await expect(page.getByPlaceholder("Max amount")).toBeVisible();
    // Default checked — matches D-01's include_transfers default true.
    await expect(page.getByRole("checkbox", { name: "Show transfers" })).toBeChecked();

    await page.getByPlaceholder("Search merchant or notes…").fill("sate");
    await expect.poll(() => lastUrl).toContain("q=sate");
  });
});

test.describe("Records out-of-order replies", () => {
  for (const status of [200, 500]) {
    test(`a late ${status} reply to an older filter does not replace newer results`, async ({ page }) => {
      const row = (id: number, merchant: string): FixtureTx => ({
        ...transactionsFixture()[0], id, merchant,
      });
      let release = () => {};
      const held = new Promise<void>((r) => { release = r; });
      let slowRequested = false;
      await mockSupportRoutes(page);
      await page.route("**/api/transactions*", async (route) => {
        const q = new URL(route.request().url()).searchParams.get("q");
        if (q === "slow") {
          slowRequested = true;
          await held;
          await route.fulfill({ status, json: status === 200 ? [row(901, "ZZ Slow")] : { detail: "boom" } });
          return;
        }
        await route.fulfill({ json: [q === "fast" ? row(902, "ZZ Fast") : row(900, "ZZ First")] });
      });
      await page.goto("/records");
      await expect(page.getByText("ZZ First").first()).toBeVisible();

      const search = page.getByPlaceholder("Search merchant or notes…");
      await search.fill("slow");
      await expect.poll(() => slowRequested).toBe(true);
      await search.fill("fast");
      await expect(page.getByText("ZZ Fast").first()).toBeVisible();

      const late = page.waitForResponse((r) => r.url().includes("q=slow"));
      release();
      await (await late).finished();
      await page.waitForTimeout(200); // give a wrong overwrite time to render
      await expect(page.getByText("ZZ Fast").first()).toBeVisible();
      await expect(page.getByText("ZZ Slow")).toHaveCount(0);
      await expect(page.getByText(/Couldn't load your records/)).toHaveCount(0);
    });
  }
});

test.describe("Transfer-pair collapse (REC-05, D-07)", () => {
  test("a shared transfer_pair_id renders as ONE collapsed 'Transfer: From → To' row with an unsigned amount", async ({
    page,
  }) => {
    await mockRecords(page);
    await page.goto("/records");

    // Exactly one collapsed row, not two separate legs.
    await expect(page.getByText("Transfer: Cash → Bank", { exact: true })).toHaveCount(1);
    const pairRow = page.locator("div").filter({ hasText: "Transfer: Cash → Bank" }).last();
    await expect(pairRow).toContainText(money(100000));
    // Net-neutral — unsigned, no +/- prefix (17-UI-SPEC Color table).
    await expect(pairRow).not.toContainText(`+${money(100000)}`);
    await expect(pairRow).not.toContainText(`-${money(100000)}`);
  });
});

test.describe("Multi-select + bulk actions (REC-03)", () => {
  test("selecting a row shows the bulk bar; Delete opens ConfirmDialog and POSTs bulk-delete with the selected ids", async ({
    page,
  }) => {
    await mockRecords(page);
    let bulkDeleteBody: { ids?: number[] } | null = null;
    await page.route("**/api/transactions/bulk-delete", async (route) => {
      bulkDeleteBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ deleted: bulkDeleteBody?.ids ?? [], skipped: [] }),
      });
    });

    await page.goto("/records");
    // .last() (not .first()) — the app shell (layout.tsx) wraps every page in
    // its own outer <div>s, which also match `hasText` as ancestors of any
    // row's text; the row itself is the innermost/deepest matching div, i.e.
    // last in document order (Rule 3 test-authoring fix, 17-04).
    const row = page.locator("div", { hasText: "Warung Sate" }).last();
    // Checkboxes show only in select mode (261121-m17).
    await page.getByRole("button", { name: "Select", exact: true }).click();
    await row.locator('input[type="checkbox"]').check();

    await expect(page.getByText("1 selected", { exact: true })).toBeVisible();
    // Row-level Edit/Delete now sit behind each row's ⋯ menu (menuitems exist
    // only while it is open), so the only real "Delete" <button> on the page is
    // the bulk bar's.
    await expect(page.locator("button").filter({ hasText: "Recategorize" })).toBeVisible();
    await expect(page.locator("button").filter({ hasText: "Delete" }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Done", exact: true })).toBeVisible();

    await page.locator("button").filter({ hasText: "Delete" }).first().click();
    await expect(
      page.getByText("Delete 1 records? Transfer pairs are deleted together. This can't be undone.")
    ).toBeVisible();
    // Two real <button>s now visible (bulk-bar Delete + dialog confirm) — the
    // confirm is the last one added to the DOM.
    await page.locator("button").filter({ hasText: "Delete" }).last().click();

    await expect.poll(() => bulkDeleteBody?.ids).toEqual([301]);
  });

  // Select the three plain rows (301, 304, 306), answer bulk-delete with the given split, confirm.
  async function bulkDeleteWith(page: import("@playwright/test").Page, deleted: number[], skipped: number[]) {
    await mockRecords(page);
    await page.route("**/api/transactions/bulk-delete", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          deleted,
          skipped: skipped.map((id) => ({ id, reason: "This transfer touches an account you can't change" })),
        }),
      })
    );
    await page.goto("/records");
    await page.getByRole("button", { name: "Select", exact: true }).click();
    for (const name of ["Warung Sate", "Employer", "Grab"]) {
      await page.locator("div", { hasText: name }).last().locator('input[type="checkbox"]').check();
    }
    await page.locator("button").filter({ hasText: "Delete" }).first().click();
    await page.locator("button").filter({ hasText: "Delete" }).last().click();
  }
  const checked = (page: import("@playwright/test").Page, name: string) =>
    page.locator("div", { hasText: name }).last().locator('input[type="checkbox"]');

  test("a partial bulk delete keeps select mode, leaves the refused rows selected and says why (WR-07)", async ({ page }) => {
    await bulkDeleteWith(page, [301], [304, 306]);
    await expect(
      page.getByText(
        "Deleted 1 of 3 records. 2 couldn't be deleted: This transfer touches an account you can't change. They are still selected."
      )
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Done", exact: true })).toBeVisible();
    await expect(page.getByText("2 selected", { exact: true })).toBeVisible();
    await expect(checked(page, "Employer")).toBeChecked();
    await expect(checked(page, "Grab")).toBeChecked();
    await expect(checked(page, "Warung Sate")).not.toBeChecked();
  });

  test("one refused row reads in the singular", async ({ page }) => {
    await bulkDeleteWith(page, [301, 304], [306]);
    await expect(
      page.getByText(
        "Deleted 2 of 3 records. 1 couldn't be deleted: This transfer touches an account you can't change. It is still selected."
      )
    ).toBeVisible();
    await expect(page.getByText("1 selected", { exact: true })).toBeVisible();
  });

  test("every row refused keeps the red line; none refused ends select mode", async ({ page }) => {
    await bulkDeleteWith(page, [], [301, 304, 306]);
    await expect(
      page.getByText("Couldn't delete these records: This transfer touches an account you can't change. Nothing was changed.")
    ).toBeVisible();
    await expect(page.getByText("3 selected", { exact: true })).toBeVisible();
  });

  test("no row refused ends select mode with no note", async ({ page }) => {
    await bulkDeleteWith(page, [301, 304, 306], []);
    await expect(page.getByRole("button", { name: "Select", exact: true })).toBeVisible();
    await expect(page.getByText(/still selected/)).toHaveCount(0);
  });

  test("Recategorize POSTs bulk-recategorize with the selected ids and chosen category", async ({
    page,
  }) => {
    await mockRecords(page);
    let recatBody: { ids?: number[]; category?: string } | null = null;
    await page.route("**/api/transactions/bulk-recategorize", async (route) => {
      recatBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ recategorized: recatBody?.ids ?? [], skipped: [] }),
      });
    });

    await page.goto("/records");
    // .last() (not .first()) — the app shell (layout.tsx) wraps every page in
    // its own outer <div>s, which also match `hasText` as ancestors of any
    // row's text; the row itself is the innermost/deepest matching div, i.e.
    // last in document order (Rule 3 test-authoring fix, 17-04).
    const row = page.locator("div", { hasText: "Warung Sate" }).last();
    // Checkboxes show only in select mode (261121-m17).
    await page.getByRole("button", { name: "Select", exact: true }).click();
    await row.locator('input[type="checkbox"]').check();

    const bulkBar = page.locator(".rec-bulk");
    // The category list shows only after Recategorize is pressed.
    await expect(bulkBar.locator("select")).toHaveCount(0);
    await bulkBar.getByRole("button", { name: "Recategorize" }).click();
    await bulkBar.locator("select").selectOption("Transport");
    await bulkBar.getByRole("button", { name: "Apply" }).click();

    await expect.poll(() => recatBody?.category).toBe("Transport");
    await expect.poll(() => recatBody?.ids).toEqual([301]);
  });
});

test.describe('Pagination — "Load 100 more" (REC-01)', () => {
  test("appears when a full 100-row page returns", async ({ page }) => {
    await mockSupportRoutes(page);
    const fullPage: FixtureTx[] = Array.from({ length: 100 }, (_, i) => ({
      id: 2000 + i,
      date: isoAt(0),
      amount: -1000 * (i + 1),
      category: "Food & Drinks",
      merchant: `Merchant ${i}`,
      account_id: 1,
      notes: null,
      is_transfer: false,
      transfer_pair_id: null,
    }));
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().method() !== "GET") {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(fullPage),
      });
    });

    await page.goto("/records");
    await expect(page.getByRole("button", { name: "Load 100 more" })).toBeVisible();
  });

  test("is disabled while a filter refetch is running", async ({ page }) => {
    const fullPage = Array.from({ length: 100 }, (_, i) => ({ ...transactionsFixture()[0], id: 3000 + i }));
    let release = () => {};
    const held = new Promise<void>((r) => { release = r; });
    await mockSupportRoutes(page);
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().url().includes("q=slow")) await held;
      await route.fulfill({ json: fullPage });
    });
    await page.goto("/records");
    const more = page.getByRole("button", { name: "Load 100 more" });
    await expect(more).toBeEnabled();
    await page.getByPlaceholder("Search merchant or notes…").fill("slow");
    await expect(more).toBeDisabled();
    release();
    await expect(more).toBeEnabled();
  });

  test("is hidden when a short page returns", async ({ page }) => {
    await mockRecords(page);
    await page.goto("/records");
    await expect(page.getByRole("button", { name: "Load 100 more" })).toHaveCount(0);
  });
});

test.describe("Row options menu (quick 261011-mgj)", () => {
  test("row options menu opens Edit and Delete", async ({ page }) => {
    await mockRecords(page);
    await page.goto("/records");
    const tx = transactionsFixture().find((t) => t.id === 301)!;
    const opts = page.getByRole("button", {
      name: `Record options: ${tx.merchant} on ${fmtRowDate(tx.date)}`,
      exact: true,
    });

    await opts.click();
    await expect(page.getByRole("menuitem")).toHaveText(["Edit", "Delete"]);
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    await expect(page.getByText("Edit transaction", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByText("Edit transaction", { exact: true })).toBeHidden();

    await opts.click();
    await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
    await expect(
      page.getByText("Delete this transaction? This can't be undone.")
    ).toBeVisible();
    // Never confirmed: cancel with Escape and check focus returns to the row's ⋯.
    await page.keyboard.press("Escape");
    await expect(
      page.getByText("Delete this transaction? This can't be undone.")
    ).toBeHidden();
    await expect(opts).toBeFocused();
  });

  test("confirming a row Delete sends DELETE for that record", async ({ page }) => {
    await mockRecords(page);
    let deleted = false;
    await page.route("**/api/transactions/301", async (route) => {
      if (route.request().method() !== "DELETE") return route.fallback();
      deleted = true;
      await route.fulfill({ json: { status: "deleted" } });
    });
    await page.goto("/records");
    const tx = transactionsFixture().find((t) => t.id === 301)!;
    await page
      .getByRole("button", { name: `Record options: ${tx.merchant} on ${fmtRowDate(tx.date)}`, exact: true })
      .click();
    await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect.poll(() => deleted).toBe(true);
  });
});

// Phase 37-07 — chat source chips open Records pre-filtered (D-14/D-14a/D-14b).
test.describe("Records URL-seeded filters and pills (37-07)", () => {
  const SEEDED =
    "/records?date_from=2026-09-01&date_to=2026-09-30&category=Food&type=expense&cashflow=1";

  async function captureRequests(page: Page): Promise<URL[]> {
    const urls: URL[] = [];
    await mockSupportRoutes(page);
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().method() !== "GET") {
        await route.fallback();
        return;
      }
      urls.push(new URL(route.request().url()));
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(transactionsFixture()),
      });
    });
    return urls;
  }

  test("the FIRST request already carries the chip filters, incl. cashflow=true", async ({ page }) => {
    const urls = await captureRequests(page);
    await page.goto(SEEDED);
    await expect(page.getByTestId("records-pill-dates")).toBeVisible();
    const first = urls[0];
    expect(first.searchParams.get("date_from")).toBe("2026-09-01");
    expect(first.searchParams.get("date_to")).toBe("2026-09-30");
    expect(first.searchParams.get("category")).toBe("Food");
    expect(first.searchParams.get("type")).toBe("expense");
    expect(first.searchParams.get("cashflow")).toBe("true");
  });

  test("pills read as specified and a seeded unknown category is a selected option", async ({ page }) => {
    await captureRequests(page);
    await page.goto(SEEDED);
    await expect(page.getByTestId("records-pill-dates")).toContainText("Sep 1 – Sep 30, 2026");
    await expect(page.getByTestId("records-pill-cashflow")).toContainText("Cash-flow only");
    await expect(page.locator("select").nth(1)).toHaveValue("Food");
    await expect(page.locator("select").nth(1).locator("option:checked")).toHaveText("Food");
  });

  test("removing a pill refetches without that filter and leaves the URL unchanged", async ({ page }) => {
    const urls = await captureRequests(page);
    await page.goto(SEEDED);
    await expect(page.getByTestId("records-pill-dates")).toBeVisible();

    await page.getByRole("button", { name: /Remove date filter/ }).click();
    await expect(page.getByTestId("records-pill-dates")).toHaveCount(0);
    await expect.poll(() => urls.at(-1)!.searchParams.has("date_from")).toBe(false);
    expect(urls.at(-1)!.searchParams.has("date_to")).toBe(false);
    expect(urls.at(-1)!.searchParams.get("cashflow")).toBe("true");

    await page.getByRole("button", { name: "Remove cash-flow filter" }).click();
    await expect(page.getByTestId("records-pill-cashflow")).toHaveCount(0);
    await expect.poll(() => urls.at(-1)!.searchParams.has("cashflow")).toBe(false);
    expect(page.url()).toContain(SEEDED);
  });

  test("no params: no cashflow, no dates, no pills; bad and impossible-date seeds are ignored", async ({ page }) => {
    const urls = await captureRequests(page);
    await page.goto("/records?date_from=2026-02-31&date_to=2026-13-45&type=bogus&account_id=1%3Bx");
    await expect(page.getByText("Today", { exact: true })).toBeVisible();
    for (const k of ["cashflow", "date_from", "date_to", "type", "account_id"]) {
      expect(urls[0].searchParams.has(k)).toBe(false);
    }
    await expect(page.getByRole("group", { name: "Active filters" })).toHaveCount(0);
  });
});

// Phase 44 (ENTRY-01, D-09) — the record modal takes its currency from the
// account and never sends one. Synthetic ZZ44 data; every non-GET route is
// fulfilled here, so nothing can reach a live backend.
const accountsWithUsd = () => [
  ...accountsFixture(),
  { id: 3, name: "ZZ44 Wallet", currency: "USD" },
  { id: 4, name: "ZZ44 Spare", currency: "USD" },
];

test.describe("Record modal currency (Phase 44)", () => {
  test("record modal takes currency from the account", async ({ page }) => {
    await mockRecords(page, transactionsFixture(), accountsWithUsd().slice(0, 3));
    let posted: Record<string, unknown> | null = null;
    await page.route("**/api/transactions", async (route) => {
      if (route.request().method() !== "POST") {
        await route.fallback();
        return;
      }
      posted = route.request().postDataJSON();
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({ id: 999 }),
      });
    });
    await page.goto("/records");
    await page.getByRole("button", { name: "+ Add record" }).click();

    await expect(page.getByRole("textbox", { name: "Currency" })).toHaveCount(0);
    const chip = page.getByLabel("Currency", { exact: true });
    await expect(chip).toHaveText("IDR");
    await page.getByLabel("Account", { exact: true }).selectOption({ label: "ZZ44 Wallet" });
    await expect(chip).toHaveText("USD");

    await page.getByLabel("Amount", { exact: true }).fill("12.34");
    await page.getByRole("button", { name: "Add transaction", exact: true }).click();

    await expect.poll(() => posted !== null).toBe(true);
    const body = posted as unknown as Record<string, unknown>;
    expect(Object.keys(body)).not.toContain("currency");
    expect(body.amount).toBe(-12.34);
    expect(body.account).toBe("ZZ44 Wallet");
  });

  test("edit mode shows the stored row currency", async ({ page }) => {
    const row: FixtureTx = {
      id: 307, date: isoAt(2), amount: -12.34, category: "Transport",
      merchant: "ZZ44 Vendor", account_id: 3, notes: null,
      is_transfer: false, transfer_pair_id: null, currency: "USD",
    };
    await mockRecords(page, [row], accountsWithUsd().slice(0, 3));
    await page.goto("/records");
    await page
      .getByRole("button", {
        name: `Record options: ZZ44 Vendor on ${fmtRowDate(row.date)}`,
        exact: true,
      })
      .click();
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    await expect(page.getByLabel("Currency", { exact: true })).toHaveText("USD");
  });

  // Phase 45 (D-10): To lists every other account; a cross-currency pair asks
  // for the received amount. Synthetic ZZ45 data; every non-GET route and every
  // /api/fx/rate request is fulfilled here, nothing reaches a live backend.
  const accountsZZ45 = () => [
    { id: 1, name: "ZZ45 Wallet", currency: "USD" },
    { id: 2, name: "ZZ45 Bank", currency: "IDR" },
    { id: 3, name: "ZZ45 Cash", currency: "IDR" },
  ];

  async function openTransfer(
    page: Page,
    opts: { accounts?: unknown[]; fx?: (route: Route) => Promise<void> } = {}
  ) {
    await mockRecords(page, transactionsFixture(), opts.accounts ?? accountsZZ45());
    await page.route("**/api/fx/rate**", opts.fx ?? (async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ currency: "USD", on: "2026-10-30", rate: "16250", rate_date: "2026-10-30" }),
      });
    }));
    const box: { posted: Record<string, unknown> | null } = { posted: null };
    await page.route("**/api/transactions/transfer", async (route) => {
      if (route.request().method() !== "POST") {
        await route.fulfill({ status: 405, body: "{}" });
        return;
      }
      box.posted = route.request().postDataJSON();
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({ leg_a_id: 1, leg_b_id: 2, transfer_pair_id: 1 }),
      });
    });
    await page.goto("/records");
    await page.getByRole("button", { name: "+ Add record" }).click();
    await page.getByRole("button", { name: "Transfer", exact: true }).click();
    return box;
  }

  test("cross-currency transfer asks for the received amount", async ({ page }) => {
    const box = await openTransfer(page);
    const from = page.getByLabel("From account", { exact: true });
    const to = page.getByLabel("To account", { exact: true });
    await from.selectOption({ label: "ZZ45 Wallet" });
    await expect(to.locator("option")).toHaveText(["ZZ45 Bank", "ZZ45 Cash"]);
    await expect(page.getByText(/Only .* accounts are listed/)).toHaveCount(0);

    await expect(page.getByLabel("Amount sent (USD)", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Amount received (IDR)", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Currency", { exact: true })).toHaveText("USD");
    await expect(page.getByLabel("Received currency", { exact: true })).toHaveText("IDR");

    const save = page.getByRole("button", { name: "Add transfer", exact: true });
    await expect(save).toBeDisabled();
    await page.getByLabel("Amount sent (USD)", { exact: true }).fill("100");
    await expect(save).toBeDisabled();
    await page.getByLabel("Amount received (IDR)", { exact: true }).fill("1631000");
    await expect(save).toBeEnabled();
    await expect(
      page.getByText("Implied 1 USD = 16,310 IDR · ECB 16,250 (rate of 30 Oct 2026)")
    ).toBeVisible();

    await save.click();
    await expect.poll(() => box.posted !== null).toBe(true);
    const body = box.posted as unknown as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(["amount", "date", "from_account", "notes", "to_account", "to_amount"]);
    expect(body.amount).toBe(100);
    expect(body.to_amount).toBe(1631000);
    expect(body.to_account).toBe("ZZ45 Bank");
  });

  for (const mode of ["null", "500", "slow"] as const) {
    test(`ECB rate ${mode === "slow" ? "checking" : "unavailable"} (${mode})`, async ({ page }) => {
      await openTransfer(page, {
        fx: async (route) => {
          if (mode === "slow") await new Promise((r) => setTimeout(r, 1500));
          if (mode === "500") {
            await route.fulfill({ status: 500, body: "{}" });
            return;
          }
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ currency: "USD", on: "2026-10-30", rate: null, rate_date: null }),
          });
        },
      });
      await page.getByLabel("From account", { exact: true }).selectOption({ label: "ZZ45 Wallet" });
      await page.getByLabel("Amount sent (USD)", { exact: true }).fill("100");
      await page.getByLabel("Amount received (IDR)", { exact: true }).fill("1631000");
      if (mode === "slow") {
        await expect(page.getByText("Implied 1 USD = 16,310 IDR · checking ECB rate…")).toBeVisible();
        await expect(page.getByRole("button", { name: "Add transfer", exact: true })).toBeEnabled();
      }
      await expect(page.getByText("Implied 1 USD = 16,310 IDR · ECB rate unavailable")).toBeVisible({
        timeout: 8000,
      });
      await expect(page.getByRole("button", { name: "Add transfer", exact: true })).toBeEnabled();
    });
  }

  test("same-currency transfer is unchanged", async ({ page }) => {
    const box = await openTransfer(page);
    const from = page.getByLabel("From account", { exact: true });
    const to = page.getByLabel("To account", { exact: true });
    await from.selectOption({ label: "ZZ45 Bank" });
    await to.selectOption({ label: "ZZ45 Cash" });
    await expect(page.getByLabel("Amount", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Amount received (USD)", { exact: false })).toHaveCount(0);
    await expect(page.getByLabel("Received currency", { exact: true })).toHaveCount(0);

    // Cross, fill the second amount, then back to same-currency: row hides, value dropped.
    await to.selectOption({ label: "ZZ45 Wallet" });
    const second = page.getByLabel("Amount received (USD)", { exact: true });
    await expect(second).toHaveValue("");
    await second.fill("5");
    await to.selectOption({ label: "ZZ45 Cash" });
    await expect(second).toHaveCount(0);
    await to.selectOption({ label: "ZZ45 Wallet" });
    await expect(page.getByLabel("Amount received (USD)", { exact: true })).toHaveValue("");
    await to.selectOption({ label: "ZZ45 Cash" });

    await page.getByLabel("Amount", { exact: true }).fill("25000");
    await page.getByRole("button", { name: "Add transfer", exact: true }).click();
    await expect.poll(() => box.posted !== null).toBe(true);
    const body = box.posted as unknown as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(["amount", "date", "from_account", "notes", "to_account"]);
  });

  test("transfer with no other account", async ({ page }) => {
    await openTransfer(page, { accounts: [{ id: 1, name: "ZZ45 Wallet", currency: "USD" }] });
    await expect(page.getByText("No other account to transfer to.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Add transfer", exact: true })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Save & add another" })).toBeDisabled();
  });
});

test.describe("Records USD rows (Phase 44 D-13, D-14)", () => {
  test("USD rows show native, ≈ IDR and the rate", async ({ page }) => {
    const rows: FixtureTx[] = [
      ...transactionsFixture(),
      {
        id: 401, date: isoAt(3), amount: -12.34, currency: "USD", category: "Food & Drinks",
        merchant: "ZZ44 Priced", account_id: 3, notes: null,
        is_transfer: false, transfer_pair_id: null,
        amount_idr: -200525, fx_rate: 16250, fx_rate_date: "2026-10-30",
      },
      {
        id: 402, date: isoAt(3), amount: -5, currency: "USD", category: "Food & Drinks",
        merchant: "ZZ44 Unpriced", account_id: 3, notes: null,
        is_transfer: false, transfer_pair_id: null,
        amount_idr: null, fx_rate: null, fx_rate_date: null,
      },
    ];
    await mockRecords(page, rows, [...accountsFixture(), { id: 3, name: "ZZ44 Wallet", currency: "USD" }]);
    await page.goto("/records");

    const priced = page.getByTitle("1 USD = 16,250 IDR · rate of 30 Oct 2026");
    await expect(priced).toHaveCount(1);
    await expect(priced).toContainText("-12.34 USD");
    await expect(priced).toContainText("≈ -200,525");

    const noRate = page.getByText("no rate yet", { exact: true });
    await expect(noRate).toHaveCount(1);
    await expect(noRate.locator("xpath=../..")).toContainText("-5.00 USD");
    await expect(noRate.locator("xpath=../..")).not.toHaveAttribute("title", /.*/);

    // The IDR row is untouched: signed amount only, no secondary line, no title.
    const idr = page.getByText(signed(-25000), { exact: true });
    await expect(idr).toHaveCount(1);
    await expect(idr).not.toHaveAttribute("title", /.*/);
    await expect(page.getByText("≈")).toHaveCount(1);
  });

  test("daily net adds IDR values only", async ({ page }) => {
    const usd = (id: number, day: number, amount: number, idr: number | null, extra: Partial<FixtureTx> = {}): FixtureTx => ({
      id, date: isoAt(day), amount, currency: "USD", category: "Food & Drinks",
      merchant: `ZZ44 usd ${id}`, account_id: 3, notes: null,
      is_transfer: false, transfer_pair_id: null,
      amount_idr: idr, fx_rate: idr == null ? null : 16250, fx_rate_date: idr == null ? null : "2026-10-30",
      ...extra,
    });
    const idrRow = (id: number, day: number): FixtureTx => ({
      id, date: isoAt(day), amount: -25000, category: "Food & Drinks",
      merchant: `ZZ44 idr ${id}`, account_id: 1, notes: null,
      is_transfer: false, transfer_pair_id: null,
    });
    const rows: FixtureTx[] = [
      idrRow(501, 4), usd(502, 4, -12.34, -200525),
      idrRow(511, 5), usd(512, 5, -5, null),
      usd(521, 6, -5, null),
      usd(531, 7, -25.5, -414375, { is_transfer: true, transfer_pair_id: 777, account_id: 3 }),
      usd(532, 7, 25.5, 414375, { is_transfer: true, transfer_pair_id: 777, account_id: 4 }),
    ];
    await mockRecords(page, rows, [
      ...accountsFixture(),
      { id: 3, name: "ZZ44 Wallet", currency: "USD" },
      { id: 4, name: "ZZ44 Vault", currency: "USD" },
    ]);
    await page.goto("/records");

    await expect(page.getByText(`Net ${signed(-225525)}`, { exact: true })).toBeVisible();
    await expect(page.getByText(/^Net -25,000 · 1 unconverted$/)).toBeVisible();
    await expect(page.getByText(/^Net – · 1 unconverted$/)).toBeVisible();

    const pair = page.getByText("25.50 USD", { exact: false });
    await expect(pair).toHaveCount(1);
    await expect(pair).toContainText("≈ 414,375");
  });
});

test.describe("Records cross-currency pair (Phase 45 D-09)", () => {
  const accts = [
    { id: 1, name: "ZZ45 Wallet", currency: "USD" },
    { id: 2, name: "ZZ45 Bank", currency: "IDR" },
  ];
  // Synthetic pair on 1996-03-02; the USD leg carries the rate the backend stored.
  const pair = (usd: Partial<FixtureTx>, usdOut = true): FixtureTx[] => {
    const usdLeg: FixtureTx = {
      id: 601, date: "1996-03-02T10:00:00Z", amount: usdOut ? -100 : 100, currency: "USD",
      category: "Transfer", merchant: null, account_id: 1, notes: null,
      is_transfer: true, transfer_pair_id: 888,
      amount_idr: usdOut ? -1625000 : 1625000, fx_rate: 16250, fx_rate_date: "1996-03-01",
      ...usd,
    };
    const idrLeg: FixtureTx = {
      id: 602, date: "1996-03-02T10:00:00Z", amount: usdOut ? 1631000 : -1631000, category: "Transfer",
      merchant: null, account_id: 2, notes: null, is_transfer: true, transfer_pair_id: 888,
    };
    return [usdLeg, idrLeg];
  };
  async function open(page: Page, rows: FixtureTx[]) {
    const fx: string[] = [];
    page.on("request", (r) => {
      if (r.url().includes("/api/fx/rate")) fx.push(r.url());
    });
    await mockRecords(page, rows, accts);
    await page.goto("/records");
    return fx;
  }

  test("cross-currency pair shows both amounts and the rate", async ({ page }) => {
    const fx = await open(page, pair({}));
    const received = page.getByText("received 1,631,000", { exact: true });
    await expect(received).toHaveCount(1);
    await expect(received.locator("xpath=..")).toContainText("100.00 USD");
    await expect(received.locator("xpath=..")).not.toContainText("≈");
    await expect(
      page.getByText("2 Mar 1996 · Implied 1 USD = 16,310 IDR · ECB 16,250 (rate of 1 Mar 1996)", {
        exact: true,
      })
    ).toHaveCount(1);
    expect(fx).toEqual([]);
  });

  test("cross-currency pair without a rate", async ({ page }) => {
    await open(page, pair({ fx_rate: null, fx_rate_date: null, amount_idr: null }));
    await expect(
      page.getByText("2 Mar 1996 · Implied 1 USD = 16,310 IDR · ECB rate unavailable", { exact: true })
    ).toHaveCount(1);
  });

  test("the USD side can be the incoming leg", async ({ page }) => {
    await open(page, pair({}, false));
    const received = page.getByText("received 100.00 USD", { exact: true });
    await expect(received).toHaveCount(1);
    await expect(received.locator("xpath=..")).toContainText("1,631,000");
    await expect(
      page.getByText("2 Mar 1996 · Implied 1 USD = 16,310 IDR · ECB 16,250 (rate of 1 Mar 1996)", {
        exact: true,
      })
    ).toHaveCount(1);
  });
});

// Phase 49 plan 09: sharing on the ledger. Synthetic users and accounts, 1995 dates.
test.describe("Records sharing (Phase 49)", () => {
  const accts = [
    { id: 1, name: "Household Bills", is_owner: false, member_usernames: [] },
    { id: 2, name: "Joint Savings", is_owner: true, member_usernames: ["sam"] },
    { id: 3, name: "Pocket", is_owner: true, member_usernames: [] },
  ];
  const base = { currency: "IDR", notes: null, is_transfer: false, transfer_pair_id: null };
  const row = (o: Partial<FixtureTx>): FixtureTx => ({
    id: 1, date: "1995-03-03T10:00:00Z", amount: -10000, category: "Food & Drinks",
    merchant: "Market", account_id: 3, ...base, ...o,
  });
  const when = fmtRowDate("1995-03-03T10:00:00Z");

  test("a shared account's rows say who added them, a private one's do not", async ({ page }) => {
    await mockRecords(
      page,
      [
        row({ id: 11, merchant: "Rent share", account_id: 1, created_by: "sam" }),
        row({ id: 12, merchant: "Own on shared", account_id: 2, created_by: "alex" }),
        row({ id: 13, merchant: "Adjusted", account_id: 2, category: "Adjustment", is_transfer: true, created_by: "alex" }),
        row({ id: 14, merchant: "Private lunch", account_id: 3, created_by: "alex" }),
      ],
      accts
    );
    await page.goto("/records");
    await expect(page.getByText(`Food & Drinks · ${when} · Added by sam`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Food & Drinks · ${when} · Added by alex`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Adjustment · transfer · ${when} · Added by alex`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Food & Drinks · ${when}`, { exact: true })).toHaveCount(1);
    await expect(page.getByText("Added by", { exact: false })).toHaveCount(3);
  });

  test("a row from someone else's proposal names the proposer and the approver (D-11)", async ({ page }) => {
    await mockRecords(
      page,
      [
        row({ id: 51, account_id: 2, created_by: "riley", proposed_by: "sam" }),
        row({ id: 52, category: "Transport", account_id: 2, created_by: "riley", proposed_by: "riley" }),
        row({ id: 53, category: "Health", account_id: 2, created_by: "riley", proposed_by: null }),
        row({ id: 54, category: "Fun", account_id: 3, created_by: "riley", proposed_by: "sam" }),
      ],
      accts
    );
    await page.goto("/records");
    await expect(
      page.getByText(`Food & Drinks · ${when} · Proposed by sam · approved by riley`, { exact: true })
    ).toHaveCount(1);
    await expect(page.getByText(`Transport · ${when} · Added by riley`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Health · ${when} · Added by riley`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Fun · ${when}`, { exact: true })).toHaveCount(1); // private account
  });

  const menu = async (page: Page, name: string) => {
    await page.getByRole("button", { name: `Record options: ${name} on ${when}`, exact: true }).click();
  };

  test("a transfer whose other leg is hidden reads plainly and is locked", async ({ page }) => {
    await mockRecords(
      page,
      [
        row({ id: 21, amount: -50000, category: "Transfer", merchant: null, account_id: 2, is_transfer: true, transfer_pair_id: 7, counter_leg_hidden: true, created_by: "alex" }),
        row({ id: 22, amount: 25000, category: "Transfer", merchant: null, account_id: 3, is_transfer: true, transfer_pair_id: 8, counter_leg_hidden: true }),
      ],
      accts
    );
    await page.goto("/records");
    await expect(page.getByText("Transfer to another account", { exact: true })).toBeVisible();
    await expect(page.getByText("Transfer from another account", { exact: true })).toBeVisible();
    await expect(page.getByText(`Transfer · ${when} · Added by alex`, { exact: true })).toHaveCount(1);
    await expect(page.getByText(`Transfer · ${when}`, { exact: true })).toHaveCount(1);
    await expect(page.getByText("(transfer)")).toHaveCount(0);

    await menu(page, "Transfer to another account");
    for (const item of ["Edit", "Delete"]) {
      const it = page.getByRole("menuitem", { name: item, exact: true });
      await expect(it).toHaveAttribute("aria-disabled", "true");
      await expect(it).toHaveAttribute("title", "This transfer touches an account you can't change");
    }
    await page.getByRole("menuitem", { name: "Delete", exact: true }).click({ force: true });
    await expect(page.getByText("Delete this transfer?", { exact: false })).toHaveCount(0);
  });

  test("a transfer leg whose sibling is only filtered out keeps its tag and menu", async ({ page }) => {
    await mockRecords(
      page,
      [row({ id: 31, amount: -50000, category: "Transfer", merchant: "Move", account_id: 3, is_transfer: true, transfer_pair_id: 9 })],
      accts
    );
    await page.goto("/records");
    await expect(page.getByText("(transfer)")).toHaveCount(1);
    await menu(page, "Move (transfer)");
    await expect(page.getByRole("menuitem", { name: "Delete", exact: true })).not.toHaveAttribute("aria-disabled", "true");
  });

  test("someone else's trade leg is labelled and locked, the owner's is untouched", async ({ page }) => {
    await mockRecords(
      page,
      [
        row({ id: 41, merchant: "Buy ZZTK", category: "Investment", account_id: 2, trade_kind: "buy", trade_locked: true, created_by: "alex" }),
        row({ id: 42, merchant: "Sell ZZTK", category: "Investment", account_id: 2, amount: 9000, trade_kind: "sell", trade_locked: true }),
        row({ id: 43, merchant: "Coupon ZZTK", category: "Investment", account_id: 2, amount: 800, trade_kind: "coupon", trade_locked: true }),
        row({ id: 44, merchant: "Buy MINE", category: "Investment", account_id: 3, trade_kind: "buy", trade_locked: false }),
        row({ id: 45, merchant: null, category: "Investment", account_id: 3, trade_kind: null, trade_locked: false }),
      ],
      accts
    );
    await page.goto("/records");
    for (const t of ["Investment purchase", "Investment sale", "Investment income"]) {
      await expect(page.getByText(t, { exact: true })).toHaveCount(1);
    }
    await expect(page.getByText(`Investment · ${when} · Added by alex`, { exact: true })).toHaveCount(1);
    await expect(page.getByText("ZZTK")).toHaveCount(0);
    await expect(page.getByText("Buy MINE", { exact: true })).toBeVisible();

    await menu(page, "Investment purchase");
    for (const item of ["Edit", "Delete"]) {
      const it = page.getByRole("menuitem", { name: item, exact: true });
      await expect(it).toHaveAttribute("aria-disabled", "true");
      await expect(it).toHaveAttribute("title", "This is part of an investment trade; change it from the investment");
    }
    await page.keyboard.press("Escape");
    await menu(page, "Buy MINE");
    await expect(page.getByRole("menuitem", { name: "Edit", exact: true })).not.toHaveAttribute("aria-disabled", "true");
    await page.keyboard.press("Escape");
    // The leg whose trade is gone (closing sell) is unlocked and shows its category only.
    await menu(page, "Investment");
    await expect(page.getByRole("menuitem", { name: "Delete", exact: true })).not.toHaveAttribute("aria-disabled", "true");
  });

  test("a locked row can't be selected and Select all skips it", async ({ page }) => {
    await mockRecords(
      page,
      [
        row({ id: 51, merchant: "Buy ZZTK", account_id: 2, trade_kind: "buy", trade_locked: true }),
        row({ id: 52, merchant: "Snack", account_id: 3 }),
      ],
      accts
    );
    await page.goto("/records");
    await page.getByRole("button", { name: "Select", exact: true }).click();
    const box = page.getByRole("checkbox", { name: `Select Investment purchase on ${when}` });
    await expect(box).toBeDisabled();
    await expect(box).toHaveAttribute("title", "This is part of an investment trade; change it from the investment");
    await page.getByRole("button", { name: "Select all", exact: true }).click();
    await expect(page.getByText("1 selected", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Unselect all", exact: true })).toBeVisible();
  });

  test("deleting a record that is gone says so and refreshes the list", async ({ page }) => {
    let fetches = 0;
    await mockSupportRoutes(page, accts);
    await page.route("**/api/transactions/61", (route) =>
      route.fulfill({ status: 404, json: { detail: "Transaction not found" } })
    );
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      fetches += 1;
      await route.fulfill({ json: [row({ id: 61, merchant: "Snack" })] });
    });
    await page.goto("/records");
    await expect(page.getByText("Snack", { exact: true })).toBeVisible();
    const before = fetches;
    await menu(page, "Snack");
    await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "That record isn't there any more. It may have been deleted. The list has been refreshed." })
    ).toBeVisible();
    await expect.poll(() => fetches).toBeGreaterThan(before);
  });

  test("editing a record that is gone says so and refreshes the list", async ({ page }) => {
    let fetches = 0;
    await mockSupportRoutes(page, accts);
    await page.route("**/api/transactions/62", (route) =>
      route.fulfill({ status: 404, json: { detail: "Transaction not found" } })
    );
    await page.route("**/api/transactions*", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      fetches += 1;
      await route.fulfill({ json: [row({ id: 62, merchant: "Snack" })] });
    });
    await page.goto("/records");
    await expect(page.getByText("Snack", { exact: true })).toBeVisible();
    const before = fetches;
    await menu(page, "Snack");
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    await page.getByRole("button", { name: /^Save/ }).click();
    await expect(page.getByRole("alert").filter({ hasText: "isn't there any more" })).toBeVisible();
    await expect.poll(() => fetches).toBeGreaterThan(before);
  });

  test("a bulk delete that skips every row shows the server's reason", async ({ page }) => {
    await mockRecords(page, [row({ id: 71, merchant: "Snack" })], accts);
    await page.route("**/api/transactions/bulk-delete", async (route) => {
      await route.fulfill({ json: { deleted: [], skipped: [{ id: 71, reason: "This transfer touches an account you can't change" }] } });
    });
    await page.goto("/records");
    await page.getByRole("button", { name: "Select", exact: true }).click();
    await page.getByRole("checkbox", { name: `Select Snack on ${when}` }).check();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
    await expect(
      page.getByText("Couldn't delete these records: This transfer touches an account you can't change. Nothing was changed.")
    ).toBeVisible();
  });
});
