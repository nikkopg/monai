# TODOS

The open-work list. `ARCHITECTURE.md` holds *decisions*; this holds *open work*.

## Agent / Chat

### Chat approve-flow Playwright spec

**What:** E2E spec: seed a proposal via the backend, mock the `/api/query-stream` SSE response, click Approve, and assert the resulting row shows up in Records; cover both the one-card and two-card cases.

**Why:** The core "ask, approve, see the change" flow has no automated browser coverage today — backend tests mock the LLM, so nothing exercises the real approve click end to end.

**Context:** The multi-proposal SSE shape (one card per proposal) and the isolated test database have both shipped. Known e2e trap: port 3001 can be a stale docker frontend left running from a previous session — use a temporary Playwright config pointed at a free port, not the project default.

**Effort:** M
**Priority:** P2
**Depends on:** isolated test database, one card per proposal (both shipped v1.4)
**Scheduled:** folded into the Capture Inbox plan (`docs/designs/capture-inbox.md`, D11) and extended to cover Inbox approve. A statement batch and an MCP capture must each land in Records.

### Discord notification forwarding

**What:** Forward bank and e-wallet push notifications from an Android phone (Tasker/MacroDroid or an open-source forwarder) to the Capture Inbox Discord bot, so each payment becomes an uncleared capture seconds after it happens.

**Why:** It's the zero-typing version of capture. The weekly statement shrinks to a reconciliation diff.

**Context:** Cut from the Capture Inbox plan (D1). Notification text formats change without warning, so every parsed row must stay uncleared until a statement clears it. Start from `backend/discord_bot.py` once the bot exists.

**Effort:** L
**Priority:** P3
**Depends on:** Capture Inbox slice 2 (Discord bot)

## Investments

### Holdings derived only from portfolio_events

**What:** Rewrite add/edit/delete holding so each one appends an opening/adjustment/closing event, and the `holdings` table becomes a pure projection recomputed from `portfolio_events` — never edited directly.

**Why:** The current dual-write design (a ledger of events plus a directly editable holdings row) has already caused two bugs: a recompute that wiped a legacy holding's quantity because it had no backing events, and a deleted holding that could reappear on the next recompute.

**Context:** Start from `backend/writes.py`'s `apply_add_holding`, `apply_edit_holding`, `apply_delete_holding` and `backend/portfolio.py`'s `recompute_holding_from_events`. The investments UI's `HoldingModal` is the main caller whose save path would need updating. The current holding-delete-while-events-exist refusal is a stopgap, not the fix.

**Effort:** L
**Priority:** P2
**Depends on:** isolated test database (shipped v1.4)

### Holdings CSV import

**What:** Bulk-import broker positions as opening portfolio events (ticker, quantity, avg cost, purchase date, currency) once holdings are event-derived.

**Why:** Re-scoped down from a standalone holdings importer: manual entry in HoldingModal already covers the core need, so this is now a convenience for loading many positions at once, not a blocking gap.

**Context:** Demoted in priority because it depends on the event-derived rewrite above — building a bulk importer against the current dual-write holdings model would just add a third write path to migrate later.

**Effort:** M
**Priority:** P4
**Depends on:** Holdings derived only from portfolio_events

## Backend

### Split backend/main.py into per-domain APIRouters

**What:** Move main.py's routes into per-domain routers — cashflow, investments, categories, chat/proposals, settings, import.

**Why:** `backend/main.py` is over 2,600 lines and is the single most crowded file in the backend; one file for every route makes any change riskier than it needs to be.

**Context:** A mechanical, behavior-neutral move, not a redesign. Do it once the full test suite can prove nothing moved — the isolated test database makes that safe now. Keep the proposal executor next to the proposal routes rather than splitting them apart.

**Effort:** M
**Priority:** P3
**Depends on:** isolated test database (shipped v1.4)

## Infrastructure / Ops

### Backup rotation

**What:** A scheduled `pg_dump` of the database, keeping 7 daily and 4 weekly dumps, with restic documented as the offsite upgrade.

**Why:** Nothing in the repo dumps the database today — the Postgres data volume is the only copy of the financial history.

**Context:** No script or CI job exists for this yet; a cron job or a scheduled container command both work. This now gates the Capture Inbox Wallet cutover (slice 4, D3). Once Wallet is retired, no other copy of new transactions exists, so cutover waits until this ships and one restore has been verified.

**Effort:** S
**Priority:** P1
**Depends on:** None
**Blocks:** Capture Inbox slice 4 (Wallet cutover)

### DESIGN.md for the paper system

**What:** Run /design-consultation to write a DESIGN.md that captures the paper tokens in `ui/app/styles.ts` plus standing rules: the component map, status shown in words with no colored stripes, and the batch/check vocabulary.

**Why:** The design system lives only as code and in a local-only mockup, so every design review re-derives it, and decisions like the Capture Inbox's 10A/11A/12A live inside a single plan.

**Context:** Recorded by the Capture Inbox design review (13A). Start from `ui/app/styles.ts` and `docs/designs/capture-inbox.md` "Design decisions". A consultation can also revisit whether the cream/serif/terracotta look still fits.

**Effort:** S
**Priority:** P3
**Depends on:** None

### Hardware note in README

**What:** A README note on the RAM a local Ollama model needs, and that the cloud model needs outbound network access.

**Why:** Someone setting this up locally for the first time has no guidance on whether their machine can run the default model.

**Context:** README currently has no RAM/hardware section at all.

**Effort:** S
**Priority:** P3
**Depends on:** None

### v2 / open-source release

**What:** A published container image and a pass over the public-facing README for a wider audience than the owner.

**Why:** CI already proves every push and PR, but there's no published image and the README is still written for a single self-hoster, not a general release.

**Context:** Defer until the app is in daily use — no urgency yet.

**Effort:** XL
**Priority:** P4
**Depends on:** None

## Out of scope (recorded so they don't get re-litigated)

Bank sync (PCI), budget tracking, weather correlation, AI market-news
filtering.
