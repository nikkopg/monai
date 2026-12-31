import { test, expect, type Page } from "@playwright/test";

import { plainCategories, summaryFixture } from "./summary-fixture";

// ---------------------------------------------------------------------------
// Settings page render spec. Since 261122-rmp Ollama is the only provider:
// a Model card (no provider switch, no API Keys card) and Preferences.
// Frontend-only render assertions; no backend is needed.
// ---------------------------------------------------------------------------

test.describe("/settings page", () => {
  test("renders the Model and Preferences cards, no API Keys", async ({ page }) => {
    await page.goto("/settings");
    await expect(page.getByRole("heading", { level: 2, name: "Model", exact: true })).toBeVisible();
    await expect(page.getByText("Preferences", { exact: true })).toBeVisible();
    await expect(page.getByText("API Keys", { exact: true })).toHaveCount(0);
  });

  test("renders the Save Model button", async ({ page }) => {
    await page.goto("/settings");
    await expect(page.getByRole("button", { name: "Save Model", exact: true })).toBeVisible();
  });

  test("offers no provider switch", async ({ page }) => {
    await page.goto("/settings");
    for (const p of ["ollama", "claude", "openai"]) {
      await expect(page.getByRole("button", { name: p, exact: true })).toHaveCount(0);
    }
  });

  // quick 261011-mgj: every row action sits behind a ⋯ menu. Synthetic data,
  // every route this test touches is mocked and non-GETs fail, so nothing can
  // reach the live backend; nothing is clicked through to a destructive action.
  test("row options menus list the same actions as before", async ({ page }) => {
    const node = (id: number, name: string, is_system: boolean) => ({
      id, name, parent_id: null, kind: "expense", color: null, effective_color: null,
      icon: null, is_system, tx_count: 0, children: [],
    });
    const accounts = [
      { id: 1, name: "ZZTest Cash", current_balance: 0, type: "liquid" },
      { id: 2, name: "ZZTest Card", current_balance: 0, type: "credit" },
    ];
    const cats = [node(1, "ZZTest Food", false), node(2, "ZZTest System", true)];
    const mock = async (pg: Page, glob: string, body: unknown) =>
      pg.route(glob, (route) =>
        route.request().method() === "GET"
          ? route.fulfill({ json: body as object })
          : route.fulfill({ status: 500, json: { detail: "blocked in test" } })
      );
    await mock(page, "**/api/categories*", cats);
    await mock(page, "**/api/cashflow/summary**", { accounts });
    await page.goto("/settings");

    const items = page.getByRole("menuitem");
    const open = (name: string) =>
      page.getByRole("button", { name, exact: true }).click();

    await open(`Category options: ${cats[0].name}`);
    await expect(items).toHaveText(["Add subcategory", "Edit", "Merge into…", "Delete"]);
    await page.keyboard.press("Escape");

    await open(`Category options: ${cats[1].name}`);
    const del = page.getByRole("menuitem", { name: "Delete", exact: true });
    await expect(del).toHaveAttribute("aria-disabled", "true");
    await expect(del).toHaveAttribute("title", "System category: can't be deleted.");
    await page.keyboard.press("Escape");

    await open(`Account options: ${accounts[0].name}`);
    await expect(items).toHaveText(["Edit", "Adjust balance", "Delete"]);
    await page.keyboard.press("Escape");

    await open(`Account options: ${accounts[1].name}`);
    await expect(items).toHaveText(["Edit", "Delete"]);
  });
});

// Phase 44-01 — AccountManager currency surfaces. Synthetic data; GETs are
// mocked and every non-GET is fulfilled by the test, so nothing reaches the
// live backend through the dev server's proxy.
test.describe("AccountManager currency (Phase 44)", () => {
  const mockSummary = async (pg: Page, accounts: object[]) => {
    await pg.route("**/api/categories*", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: [] })
        : route.fulfill({ status: 500, json: { detail: "blocked in test" } })
    );
    await pg.route("**/api/cashflow/summary**", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: { accounts } })
        : route.fulfill({ status: 500, json: { detail: "blocked in test" } })
    );
  };

  test("USD account create and chip", async ({ page }) => {
    await mockSummary(page, [
      { id: 1, name: "ZZ44 Cash", current_balance: 0, type: "liquid", currency: "IDR" },
      { id: 2, name: "ZZ44 Wallet", current_balance: 0, type: "liquid", currency: "USD" },
      { id: 3, name: "ZZ44 Card", current_balance: 0, type: "liquid" },
    ]);
    const posted: unknown[] = [];
    await page.route("**/api/accounts", (route) => {
      if (route.request().method() !== "POST") return route.fulfill({ status: 500, json: { detail: "blocked in test" } });
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: { id: 9, name: "ZZ44 New", type: "liquid", currency: "USD" } });
    });
    await page.goto("/settings");

    const chip = (name: string) =>
      page.locator("tr", { hasText: name }).getByText(/^(IDR|USD)$/);
    await expect(chip("ZZ44 Cash")).toHaveText("IDR");
    await expect(chip("ZZ44 Wallet")).toHaveText("USD");
    await expect(chip("ZZ44 Card")).toHaveText("IDR");

    await page.getByRole("button", { name: "Add account", exact: true }).click();
    const select = page.getByLabel("Account currency");
    expect(
      await select.locator("option").evaluateAll((o) => o.map((x) => (x as HTMLOptionElement).value))
    ).toEqual(["IDR", "USD"]);
    await expect(select).toHaveValue("IDR");

    await select.selectOption("USD");
    await page.getByPlaceholder("Account name").fill("ZZ44 New");
    await page.getByRole("button", { name: "Add account", exact: true }).click();
    await expect.poll(() => posted.length).toBe(1);
    expect(posted[0]).toEqual({ name: "ZZ44 New", type: "liquid", currency: "USD" });

    await page.getByRole("button", { name: "Add account", exact: true }).click();
    await expect(page.getByLabel("Account currency")).toHaveValue("IDR");
  });
  test("reassign lists same-currency accounts only", async ({ page }) => {
    await mockSummary(page, [
      { id: 1, name: "ZZ44 Cash", current_balance: 0, type: "liquid", currency: "IDR" },
      { id: 2, name: "ZZ44 Bank", current_balance: 0, type: "liquid", currency: "IDR" },
      { id: 3, name: "ZZ44 Card", current_balance: 0, type: "liquid" },
      { id: 4, name: "ZZ44 Wallet", current_balance: 0, type: "liquid", currency: "USD" },
    ]);
    const deletes: string[] = [];
    await page.route(/\/api\/accounts\/\d+/, (route) => {
      const req = route.request();
      if (req.method() !== "DELETE") return route.fulfill({ status: 500, json: { detail: "blocked in test" } });
      deletes.push(req.url());
      return req.url().includes("reassign_to")
        ? route.fulfill({ json: { status: "deleted", reassigned: 3 } })
        : route.fulfill({ status: 422, json: { detail: { message: "3 transactions use this account", affected_count: 3 } } });
    });
    await page.goto("/settings");

    const startDelete = async (name: string) => {
      await page.getByRole("button", { name: `Account options: ${name}`, exact: true }).click();
      await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
      await page.getByRole("button", { name: "Delete account", exact: true }).click();
    };

    // USD account, no other USD account: no select, disabled confirm, Cancel closes.
    await startDelete("ZZ44 Wallet");
    await expect(page.getByText("No other USD account to move these records to.")).toBeVisible();
    await expect(page.getByLabel("Destination account", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Reassign & delete", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByRole("button", { name: "Reassign & delete", exact: true })).toHaveCount(0);
    expect(deletes.filter((u) => u.includes("reassign_to"))).toEqual([]);

    // IDR account: only IDR accounts (a missing currency counts as IDR), never itself.
    await startDelete("ZZ44 Cash");
    const dest = page.getByLabel("Destination account", { exact: true });
    expect(await dest.locator("option").allTextContents()).toEqual(["ZZ44 Bank", "ZZ44 Card"]);
    const confirm = page.getByRole("button", { name: "Reassign & delete", exact: true });
    await expect(confirm).toBeEnabled();
    await confirm.click();
    await expect.poll(() => deletes.filter((u) => u.includes("reassign_to=2")).length).toBe(1);
    expect(deletes.find((u) => u.includes("reassign_to"))).toContain("/api/accounts/1?reassign_to=2");
  });

  // Phase 44-03: a USD account is adjusted in USD against its native balance.
  const openAdjust = async (page: Page, name: string) => {
    await page.goto("/settings");
    await page.getByRole("button", { name: `Account options: ${name}`, exact: true }).click();
    await page.getByRole("menuitem", { name: "Adjust balance", exact: true }).click();
  };
  const usdWallet = {
    id: 2, name: "ZZ44 Wallet", type: "liquid", currency: "USD", native_balance: 50,
    current_balance: 812_500, fx_rate: 16250, fx_as_of: "2026-10-30", fx_stale: false,
  };

  test("adjust a USD balance in USD", async ({ page }) => {
    await mockSummary(page, [usdWallet]);
    const posted: unknown[] = [];
    await page.route("**/api/accounts/2/adjust-balance", (route) => {
      if (route.request().method() !== "POST") return route.fulfill({ status: 500, json: { detail: "blocked in test" } });
      posted.push(route.request().postDataJSON());
      return route.fulfill({ status: 201, json: { status: "ok" } });
    });
    await openAdjust(page, "ZZ44 Wallet");

    await expect(page.getByText("Target balance (USD)", { exact: true })).toBeVisible();
    const target = page.locator("form input[type=number]");
    await expect(target).toHaveValue("50");
    const preview = page.getByText(/^(Adjustment:|No change)/);
    const save = page.getByRole("button", { name: "Save adjustment", exact: true });

    await target.fill("62.34");
    await expect(preview).toHaveText("Adjustment: +12.34 USD");
    await target.fill("50.001");
    await expect(preview).toHaveText("No change: target equals current balance.");
    await expect(save).toBeDisabled();
    await target.fill("40");
    await expect(preview).toHaveText("Adjustment: −10.00 USD");

    await target.fill("62.34");
    await save.click();
    await expect.poll(() => posted.length).toBe(1);
    expect(posted[0]).toEqual({ target_balance: 62.34 });
  });

  test("a USD account with no rate still opens at its native balance", async ({ page }) => {
    await mockSummary(page, [{ ...usdWallet, current_balance: null, fx_rate: null, fx_as_of: null }]);
    await openAdjust(page, "ZZ44 Wallet");
    await expect(page.locator("form input[type=number]")).toHaveValue("50");
  });

  test("an IDR account keeps its copy and Rp preview", async ({ page }) => {
    await mockSummary(page, [{ id: 1, name: "ZZ44 Cash", type: "liquid", current_balance: 1_000_000 }]);
    await openAdjust(page, "ZZ44 Cash");
    await expect(page.getByText("Target balance", { exact: true })).toBeVisible();
    const target = page.locator("form input[type=number]");
    await expect(target).toHaveValue("1000000");
    await target.fill("1500000");
    await expect(page.getByText("Adjustment: +Rp 500,000", { exact: true })).toBeVisible();
  });
});

// Category edit and merge. Synthetic data; every write is fulfilled by the test.
test.describe("CategoryManager writes", () => {
  const node = (id: number, name: string, tx_count = 0) => ({
    id, name, parent_id: null, kind: "expense", color: null, effective_color: null,
    icon: null, is_system: false, tx_count, children: [],
  });

  const mockGets = async (page: Page) => {
    await page.route("**/api/categories", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: [node(1, "ZZTest Food", 3), node(2, "ZZTest Transport")] })
        : route.fallback()
    );
    await page.route("**/api/cashflow/summary**", (route) => route.fulfill({ json: { accounts: [] } }));
  };

  test("Edit renames the category with PUT /api/categories/{id}", async ({ page }) => {
    await mockGets(page);
    let body: Record<string, unknown> | null = null;
    await page.route("**/api/categories/1", (route) => {
      if (route.request().method() !== "PUT") return route.fulfill({ status: 500, json: { detail: "blocked in test" } });
      body = route.request().postDataJSON();
      return route.fulfill({ json: { id: 1, name: "ZZTest Meals" } });
    });
    await page.goto("/settings");

    await page.getByRole("button", { name: "Category options: ZZTest Food", exact: true }).click();
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    await page.locator("input[value='ZZTest Food']").fill("ZZTest Meals");
    await page.getByRole("button", { name: "Save", exact: true }).click();

    await expect.poll(() => body?.name).toBe("ZZTest Meals");
  });

  test("Merge into… says everyone's records move, with no count, before posting", async ({ page }) => {
    await mockGets(page);
    let body: Record<string, unknown> | null = null;
    await page.route("**/api/categories/merge", (route) => {
      body = route.request().postDataJSON();
      return route.fulfill({ json: { from_name: "ZZTest Food", into_name: "ZZTest Transport", affected_count: 3 } });
    });
    await page.goto("/settings");

    await page.getByRole("button", { name: "Category options: ZZTest Food", exact: true }).click();
    await page.getByRole("menuitem", { name: "Merge into…", exact: true }).click();
    await page.getByRole("button", { name: "Merge categories", exact: true }).click();
    await expect(
      page.getByText('Merge "ZZTest Food" into "ZZTest Transport"? Every record in "ZZTest Food" moves, including other people\'s records you can\'t see. This can\'t be undone.', { exact: true })
    ).toBeVisible();
    expect(body).toBeNull();
    await page.getByRole("button", { name: "Merge", exact: true }).click();

    await expect.poll(() => body).not.toBeNull();
  });
});

// 261122-omp: the Ollama Model field picks from the models Ollama has installed.
test.describe("Ollama model picker", () => {
  const settings = {
    llm_model: "example-model:7b",
  };
  const models = [
    { name: "example-model:7b", size: 4_600_000_000, parameter_size: "7B" },
    { name: "tiny-model:1b", size: 900_000_000, parameter_size: "1B" },
  ];

  async function mockSettings(page: Page, saved = settings, list: object[] | null = models) {
    await page.route("**/api/settings", (route) => route.fulfill({ json: saved }));
    await page.route("**/api/settings/ollama-models", (route) =>
      list ? route.fulfill({ json: list }) : route.fulfill({ status: 502, json: { detail: "Couldn't reach Ollama." } })
    );
  }

  test("lists installed models with size and keeps the saved one selected", async ({ page }) => {
    await mockSettings(page);
    await page.goto("/settings");
    const field = page.locator("#set-model");
    await expect(field.locator("option")).toHaveText(["example-model:7b · 7B · 4.6 GB", "tiny-model:1b · 1B · 0.9 GB"]);
    await expect(field).toHaveValue("example-model:7b");
    await field.selectOption("tiny-model:1b");
    await expect(field).toHaveValue("tiny-model:1b");
  });

  test("a saved model that isn't installed stays, marked not installed", async ({ page }) => {
    await mockSettings(page, { ...settings, llm_model: "gone-model:3b" });
    await page.goto("/settings");
    const field = page.locator("#set-model");
    await expect(field.locator("option").first()).toHaveText("gone-model:3b (not installed)");
    await expect(field).toHaveValue("gone-model:3b");
  });

  test("Ollama unreachable: the text field comes back with a note", async ({ page }) => {
    await mockSettings(page, settings, null);
    await page.goto("/settings");
    await expect(page.getByTestId("model-note")).toHaveText("Couldn't reach Ollama, so type the model name.");
    await expect(page.locator("input#set-model")).toHaveValue("example-model:7b");
  });
});

// Phase 46 (AUTH-06): the Password card. PUT /api/auth/password is always mocked
// here, so nothing reaches a backend; passwords are generated per test.
test.describe("Password card", () => {
  const pw = (tag: string) => `synthetic-${tag}-${Math.random().toString(36).slice(2, 10)}`;
  const current = (page: Page) => page.getByLabel("Current password");
  const fresh = (page: Page) => page.getByLabel("New password", { exact: true });
  const confirm = (page: Page) => page.getByLabel("Confirm new password");
  const change = (page: Page) => page.getByRole("button", { name: "Change password" });

  async function open(page: Page, answer: (body: unknown) => { status: number; json: object } | null) {
    const bodies: unknown[] = [];
    await page.route("**/api/auth/password", async (route) => {
      if (route.request().method() !== "PUT") return route.fulfill({ status: 405, json: {} });
      bodies.push(route.request().postDataJSON());
      const a = answer(bodies.at(-1));
      if (a) await route.fulfill(a);
      // a null answer holds the request open
    });
    await page.goto("/settings");
    await page.waitForLoadState("networkidle");
    await change(page).click();
    return bodies;
  }
  async function fill(page: Page, cur: string, next: string, again = next) {
    await current(page).fill(cur);
    await fresh(page).fill(next);
    await confirm(page).fill(again);
  }

  test("starts collapsed: Change password opens the form, Cancel closes and clears it", async ({ page }) => {
    await page.goto("/settings");
    await page.waitForLoadState("networkidle");
    await expect(change(page)).toHaveAttribute("aria-expanded", "false");
    await expect(current(page)).toHaveCount(0);
    await change(page).click();
    await expect(current(page)).toBeFocused();
    await current(page).fill(pw("cur"));
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(current(page)).toHaveCount(0);
    await expect(change(page)).toBeFocused();
    await change(page).click();
    await expect(current(page)).toHaveValue("");
  });

  test("sits directly above Preferences and names the signed-in user", async ({ page }) => {
    await page.goto("/settings");
    await page.waitForLoadState("networkidle");
    await change(page).click();
    const h2 = page.getByRole("heading", { level: 2 });
    await expect(h2.filter({ hasText: "Password" })).toBeVisible();
    const names = await h2.allTextContents();
    expect(names.indexOf("Password")).toBe(names.indexOf("Preferences") - 1);
    await expect(
      page.getByText("Signed in as admin. Changing your password signs you out on every other device. This one stays signed in.")
    ).toBeVisible();
    await expect(fresh(page)).toHaveAccessibleDescription(/At least 10 characters\./);
    for (const [f, ac] of [[current(page), "current-password"], [fresh(page), "new-password"], [confirm(page), "new-password"]] as const) {
      await expect(f).toHaveAttribute("type", "password");
      await expect(f).toHaveAttribute("autocomplete", ac);
    }
  });

  test("success clears the fields, says other devices were signed out and keeps focus", async ({ page }) => {
    const bodies = await open(page, () => ({ status: 200, json: { ok: true } }));
    const [cur, next] = [pw("cur"), pw("new")];
    await fill(page, cur, next);
    await change(page).click();
    await expect(page.getByRole("status").filter({ hasText: "Password changed. Other devices were signed out." })).toBeVisible();
    expect(bodies).toEqual([{ current_password: cur, new_password: next }]);
    for (const f of [current(page), fresh(page), confirm(page)]) await expect(f).toHaveValue("");
    await expect(change(page)).toBeFocused();
  });

  test("a wrong current password is flagged under that field, which alone is cleared", async ({ page }) => {
    await open(page, () => ({ status: 422, json: { detail: "That isn't your current password." } }));
    const next = pw("new");
    await fill(page, pw("cur"), next);
    await change(page).click();
    await expect(current(page)).toHaveAccessibleDescription("That isn't your current password.");
    await expect(current(page)).toHaveAttribute("aria-invalid", "true");
    await expect(current(page)).toHaveValue("");
    await expect(fresh(page)).toHaveValue(next);
    await expect(confirm(page)).toHaveValue(next);
  });

  test("too short and mismatched are caught before any request", async ({ page }) => {
    const bodies = await open(page, () => ({ status: 200, json: { ok: true } }));
    await fill(page, pw("cur"), "short-9ch");
    await change(page).click();
    await expect(fresh(page)).toHaveAccessibleDescription(/Use at least 10 characters\./);
    await expect(fresh(page)).toHaveAttribute("aria-invalid", "true");
    await expect(fresh(page)).toBeFocused();
    await fill(page, pw("cur"), pw("a"), pw("b"));
    await change(page).click();
    await expect(confirm(page)).toHaveAccessibleDescription("The two passwords don't match.");
    await expect(fresh(page)).not.toHaveAttribute("aria-invalid", "true");
    expect(bodies).toEqual([]);
  });

  test("any other failure says the current password still works", async ({ page }) => {
    await open(page, () => ({ status: 500, json: { detail: "boom" } }));
    await fill(page, pw("cur"), pw("new"));
    await change(page).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "Couldn't change the password. Your current password still works. Try again." })
    ).toBeVisible();
  });

  test("pending: Changing…, and a second click sends nothing", async ({ page }) => {
    const bodies = await open(page, () => null);
    await fill(page, pw("cur"), pw("new"));
    await change(page).click();
    const busy = page.getByRole("button", { name: "Changing…" });
    await expect(busy).toBeVisible();
    await busy.click({ force: true });
    await page.waitForTimeout(300);
    expect(bodies).toHaveLength(1);
  });
});

test.describe("CSV upload", () => {
  test("uploading a file shows the Parsed/Inserted/Skipped result line", async ({
    page,
  }) => {
    await page.route("**/api/cashflow/summary**", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(summaryFixture({ by_category: plainCategories.slice(0, 2) })),
      });
    });
    await page.route("**/api/import", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          parsed: 10,
          inserted: 8,
          skipped: 2,
          currency: "IDR",
        }),
      });
    });

    await page.goto("/settings");
    await expect(page.getByText("Import CSV", { exact: true })).toBeVisible();

    await page.setInputFiles("input[type='file']", {
      name: "wallet-export.csv",
      mimeType: "text/csv",
      buffer: Buffer.from("date,amount\n2026-07-01,-25000\n"),
    });
    await page.getByRole("button", { name: "Upload CSV" }).click();

    await expect(page.getByText(/Parsed 10.*Inserted 8.*Skipped 2/)).toBeVisible();
  });
});
