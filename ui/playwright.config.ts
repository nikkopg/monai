import { existsSync } from "node:fs";

import { defineConfig, devices } from "@playwright/test";

import fake from "./e2e/support/fake-auth-backend.cjs";

// Sandbox note: Chromium is preinstalled at PLAYWRIGHT_BROWSERS_PATH
// (/opt/pw-browsers) with PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 set — do NOT run
// `playwright install`. We prefer the default channel resolver first and only
// fall back to an explicit executablePath if a candidate path actually exists
// (WR-08: the old config pinned a hard-coded path that doesn't exist on every
// machine, so `browserType.launch` failed 9/9). If none of the candidates
// exist we leave executablePath undefined and let Playwright's own resolver
// find the installed browser cache.
const chromiumCandidates = [
  process.env.PLAYWRIGHT_CHROMIUM_PATH,
  "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
].filter((p): p is string => Boolean(p));
const chromiumPath = chromiumCandidates.find((p) => existsSync(p));

// Dedicated e2e port (WR-08): the app's own dev script serves :3001, which a
// stale pre-Phase-18 Docker frontend also occupies — `reuseExistingServer`
// would silently test that old build. Serve on :3099 instead so no running
// container can shadow the build under test.
const PORT = 3099;
const baseURL = `http://127.0.0.1:${PORT}`;

// Sign-in and every proxied /api call go to the synthetic fake auth backend
// (Phase 46), never the live backend on :8001. Every context starts signed in
// with the fake's session token; login specs clear it.
const FAKE_API = `http://127.0.0.1:${fake.PORT}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  reporter: "line",
  use: {
    baseURL,
    storageState: {
      cookies: [
        { name: "monai_session", value: fake.SESSION_TOKEN, domain: "127.0.0.1", path: "/", expires: -1, httpOnly: true, secure: false, sameSite: "Strict" },
      ],
      origins: [],
    },
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "node e2e/support/fake-auth-backend.cjs",
      url: `${FAKE_API}/health`,
      reuseExistingServer: !process.env.CI,
      timeout: 30_000,
    },
    {
      command: `npx next dev -H 127.0.0.1 -p ${PORT}`,
      // Unauthenticated /api answers 401 (accepted as "up") without reaching the
      // backend. "/" now redirects, and Playwright follows the dev server's
      // absolute redirect to localhost, which is not bound.
      url: `${baseURL}/api/ping`,
      // E2E_LIVE (inbox-live.spec.ts) keeps the operator's backend settings.
      env: process.env.E2E_LIVE ? {} : { MONAI_API: FAKE_API, MONAI_API_KEY: fake.API_KEY, MONAI_APPROVER_KEY: "" },
      // Never reuse a foreign server in CI; locally, reuse only a server we
      // ourselves started on this dedicated port. Run with CI=1 so a server that
      // was started against another backend is never reused.
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        launchOptions: chromiumPath ? { executablePath: chromiumPath } : {},
      },
    },
  ],
});
