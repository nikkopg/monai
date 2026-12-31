import { test, expect } from "@playwright/test";
import { leaveBody, netWorthSentence, previewBalanceLine, recordsLabel, removeNetWorthLine, sharedWithLine } from "../app/lib/share";

// Browserless: pure wording checks (no page, no server). All values synthetic.

test.describe("sharedWithLine", () => {
  const own = (members: string[]) => sharedWithLine({ isOwner: true, owner: "alex", members, me: "alex" });
  const seen = (members: string[]) => sharedWithLine({ isOwner: false, owner: "alex", members, me: "sam" });

  test("owner view", () => {
    expect(own([])).toBeNull();
    expect(own(["sam"])).toBe("Shared with sam");
    expect(own(["sam", "riley"])).toBe("Shared with sam, riley");
    expect(own(["a", "b", "c"])).toBe("Shared with a, b, c");
    expect(own(["a", "b", "c", "d"])).toBe("Shared with a, b, c and 1 other");
    expect(own(["a", "b", "c", "d", "e"])).toBe("Shared with a, b, c and 2 others");
  });

  test("member view leaves the viewer out", () => {
    expect(seen(["sam"])).toBe("Owned by alex");
    expect(seen(["sam", "riley"])).toBe("Owned by alex. Also shared with riley");
    expect(seen(["sam", "a", "b", "c", "d"])).toBe("Owned by alex. Also shared with a, b, c and 1 other");
  });
});

test("recordsLabel", () => {
  expect(recordsLabel(0)).toBe("No records");
  expect(recordsLabel(1)).toBe("1 record");
  expect(recordsLabel(42)).toBe("42 records");
});

test("previewBalanceLine", () => {
  expect(previewBalanceLine("IDR", 1200000, 1200000)).toBe("Rp 1,200,000");
  expect(previewBalanceLine("USD", 80, 1280000)).toBe("USD 80.00, about Rp 1,280,000");
  expect(previewBalanceLine("USD", 800, null)).toBe(
    "USD 800.00. No exchange rate is available, so the rupiah value can't be shown yet"
  );
});

test.describe("netWorthSentence", () => {
  test("share", () => {
    expect(netWorthSentence("sam", 1200000, "add")).toBe("Adds Rp 1,200,000 to sam's net worth");
    expect(netWorthSentence("sam", -500000, "add")).toBe("Takes Rp 500,000 off sam's net worth");
    expect(netWorthSentence("sam", 0, "add")).toBe("Doesn't change sam's net worth");
    expect(netWorthSentence("sam", null, "add")).toBe("Can't be worked out until a USD rate is available");
  });

  test("remove flips the verb", () => {
    expect(netWorthSentence("sam", 1200000, "remove")).toBe("Takes Rp 1,200,000 off sam's net worth");
    expect(netWorthSentence("sam", -500000, "remove")).toBe("Adds Rp 500,000 to sam's net worth");
    expect(netWorthSentence("sam", 0, "remove")).toBe("Doesn't change sam's net worth");
    expect(netWorthSentence("sam", null, "remove")).toBe("Can't be worked out until a USD rate is available");
  });

  test("remove adds the trend clause", () => {
    expect(removeNetWorthLine("Household Bills", "sam", 1200000)).toBe(
      "Takes Rp 1,200,000 off sam's net worth, and Household Bills disappears from sam's net-worth trend for every month."
    );
    expect(removeNetWorthLine("Household Bills", "sam", null)).toBe(
      "Can't be worked out until a USD rate is available. Household Bills disappears from sam's net-worth trend for every month."
    );
  });
});

test("leaveBody", () => {
  const tail = "Records you added stay in the account. To come back, ask alex.";
  const head = "You'll no longer see this account or its records.";
  const trend = "disappears from your net-worth trend for every month";
  expect(leaveBody("alex", 1200000)).toBe(`${head} It takes Rp 1,200,000 off your net worth and ${trend}. ${tail}`);
  expect(leaveBody("alex", -500000)).toBe(`${head} It adds Rp 500,000 to your net worth and ${trend}. ${tail}`);
  expect(leaveBody("alex", 0)).toBe(`${head} It doesn't change your net worth, but it ${trend}. ${tail}`);
  expect(leaveBody("alex", null)).toBe(`${head} It leaves your net worth and ${trend}. ${tail}`);
  expect(leaveBody(undefined, null)).toContain("ask the owner.");
});
