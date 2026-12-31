// Synthetic GET /api/cashflow/summary body shared by the specs. Not a spec.

/** Top-level categories with no colour and no children. */
export const plainCategories = [
  { id: 1, name: "Food & Drinks", color: null, icon: null, total: 1_200_000, children: [] }, // pii-ok synthetic
  { id: 2, name: "Transport", color: null, icon: null, total: 500_000, children: [] }, // pii-ok synthetic
  { id: 3, name: "Shopping", color: null, icon: null, total: 300_000, children: [] }, // pii-ok synthetic
];

export function summaryFixture(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    totals: { income: 5_000_000, expense: 2_000_000, net: 3_000_000 },
    by_category: [
      {
        id: 1,
        name: "Food & Drinks",
        color: "#d8b26a",
        icon: null,
        total: 1_200_000, // pii-ok synthetic
        children: [
          { id: 11, name: "Groceries", color: "#d8b26a", icon: null, total: 700_000 }, // pii-ok synthetic
          { id: 12, name: "Restaurants", color: "#d8b26a", icon: null, total: 500_000 }, // pii-ok synthetic
        ],
      },
      { id: 2, name: "Transport", color: "#8fae9c", icon: null, total: 500_000, children: [] }, // pii-ok synthetic
      { id: 3, name: "Shopping", color: "#b5503f", icon: null, total: 300_000, children: [] }, // pii-ok synthetic
    ],
    accounts: [
      { id: 1, name: "Cash", current_balance: 4_000_000, period_net: 1_500_000 },
      { id: 2, name: "Bank", current_balance: 8_000_000, period_net: 1_500_000 },
    ],
    trend: [
      { month: "2026-02", income: 4_000_000, expense: 2_000_000, net: 2_000_000 },
      { month: "2026-03", income: 4_500_000, expense: 2_200_000, net: 2_300_000 },
      { month: "2026-04", income: 4_800_000, expense: 2_100_000, net: 2_700_000 },
      { month: "2026-05", income: 5_100_000, expense: 1_900_000, net: 3_200_000 },
      { month: "2026-06", income: 4_900_000, expense: 2_050_000, net: 2_850_000 },
      { month: "2026-07", income: 5_000_000, expense: 2_000_000, net: 3_000_000 },
    ],
    ...overrides,
  };
}
