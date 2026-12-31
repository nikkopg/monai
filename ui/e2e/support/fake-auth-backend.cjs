// Test double for the e2e dev server (phase 46): the backend's /auth/* routes,
// so sign-in can be exercised without the owner's backend. Synthetic data only.
// Not part of the app. Playwright starts it as a second webServer:
//   FAKE_AUTH_PORT=18002 node e2e/support/fake-auth-backend.cjs
const http = require("node:http");
const crypto = require("node:crypto");

const PORT = Number(process.env.FAKE_AUTH_PORT || 18002);
const API_KEY = "e2e-api-key-synthetic-0046";
const USERNAME = "admin";
const PASSWORD = "e2e-password-synthetic-0046"; // pii-ok synthetic

// Same shape as the backend's token_urlsafe(32).
const token43 = (prefix) => {
  const t = prefix.padEnd(43, "A");
  if (!/^[A-Za-z0-9_-]{43}$/.test(t)) throw new Error(`fake token ${prefix} is not 43 url-safe characters`);
  return t;
};
const SESSION_TOKEN = token43("e2eSession");
const EXPIRED_TOKEN = token43("e2eExpired");
const DOWN_TOKEN = token43("e2eDown");
const RESET_OK = token43("e2eResetOk");
const RESET_USED = token43("e2eResetUsed");
const RESET_DOWN = token43("e2eResetDown");
const INVITE_OK = token43("e2eInviteOk");
const INVITE_USED = token43("e2eInviteUsed");
const INVITE_EXPIRED = token43("e2eInviteExpired");
const INVITE_DOWN = token43("e2eInviteDown");
const INVITE_STATES = { [INVITE_OK]: "ok", [INVITE_USED]: "used", [INVITE_EXPIRED]: "expired" };

const valid = new Set([SESSION_TOKEN, DOWN_TOKEN]);
const failures = new Map();
const issue = () => {
  const t = crypto.randomBytes(32).toString("base64url");
  valid.add(t);
  return t;
};
const ADMIN = { username: USERNAME, display_name: null, is_admin: true };

const json = (res, status, body) => {
  res.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  res.end(body === undefined ? "" : JSON.stringify(body));
};

function handle(req, res, body) {
  const path = (req.url || "").split("?")[0];
  if (req.method === "GET" && path === "/health") return json(res, 200, { status: "ok" });
  if (req.headers["monai_api_key"] !== API_KEY) return json(res, 401, { detail: "Invalid or missing API key" });
  for (const h of ["cookie", "authorization", "x-monai-user"]) {
    if (h in req.headers) return json(res, 400, { detail: `fake backend: forbidden header ${h}` });
  }
  const session = req.headers["x-monai-session"];
  let data = {};
  try {
    data = body ? JSON.parse(body) : {};
  } catch {
    /* a bad body reads as empty */
  }
  const route = `${req.method} ${path}`;

  if (route === "POST /auth/login") {
    const name = String(data.username ?? "").trim().toLowerCase();
    if (name === "down") return json(res, 503, { detail: "fake backend: down" });
    if (name === USERNAME && data.password === PASSWORD) {
      failures.delete(name);
      return json(res, 200, { token: issue(), expires_at: new Date(Date.now() + 12 * 3600e3).toISOString() });
    }
    const count = (failures.get(name) ?? 0) + 1;
    failures.set(name, count);
    return json(res, 401, { detail: "Invalid username or password", slowed: count >= 6 });
  }
  if (route === "POST /auth/logout") {
    if (session === DOWN_TOKEN) return json(res, 503, { detail: "fake backend: down" });
    valid.delete(session);
    res.writeHead(204);
    return res.end();
  }
  if (route === "GET /auth/me") {
    return valid.has(session) ? json(res, 200, { ...ADMIN, preferences: {} }) : json(res, 401, { detail: "Invalid or expired session" });
  }
  // Stateless on purpose: specs run in parallel.
  if ((route === "POST /auth/reset/check" || route === "POST /auth/reset") && data.token === RESET_DOWN) {
    return json(res, 503, { detail: "fake backend: down" });
  }
  if (route === "POST /auth/reset/check") {
    if (data.token === RESET_OK) return json(res, 200, { state: "ok", username: USERNAME });
    return json(res, 200, { state: data.token === RESET_USED ? "used" : "invalid" });
  }
  if (route === "POST /auth/reset") {
    if (data.token === RESET_OK) return json(res, 200, { token: issue() });
    return json(res, 400, { state: data.token === RESET_USED ? "used" : "invalid" });
  }
  // Invites: same stateless idea; the token picks the state, the username picks a refusal.
  if ((route === "POST /auth/invite/check" || route === "POST /auth/invite") && data.token === INVITE_DOWN) {
    return json(res, 503, { detail: "fake backend: down" });
  }
  if (route === "POST /auth/invite/check") return json(res, 200, { state: INVITE_STATES[data.token] ?? "invalid" });
  if (route === "POST /auth/invite") {
    const state = INVITE_STATES[data.token] ?? "invalid";
    if (state !== "ok") return json(res, 400, { state });
    const name = String(data.username ?? "").trim().toLowerCase();
    if (name === "taken") return json(res, 422, { detail: "That username is taken. Choose another." });
    if (name === "ab") return json(res, 422, { detail: "Use 3 to 32 letters, numbers, dots, dashes or underscores." });
    if (String(data.display_name ?? "").length > 64) {
      return json(res, 422, { detail: "Use 64 characters or fewer, with no tabs or line breaks." });
    }
    return json(res, 200, { token: issue() });
  }
  if (!valid.has(session)) return json(res, 401, { detail: "Invalid or expired session" });
  // Stateless like the rest: echoes what was sent, keeps nothing.
  if (route === "PUT /me/preferences") return json(res, 200, { preferences: data });
  // What CI saw before this fake existed, when nothing listened on :8001.
  return json(res, 502, { detail: "backend unreachable" });
}

if (require.main === module) {
  http
    .createServer((req, res) => {
      let body = "";
      req.on("data", (c) => (body += c));
      req.on("end", () => handle(req, res, body));
    })
    .listen(PORT, "127.0.0.1", () => console.log(`fake auth backend on 127.0.0.1:${PORT}`));
}

module.exports = { PORT, API_KEY, USERNAME, PASSWORD, SESSION_TOKEN, EXPIRED_TOKEN, DOWN_TOKEN, RESET_OK, RESET_USED, RESET_DOWN, INVITE_OK, INVITE_USED, INVITE_EXPIRED, INVITE_DOWN };
