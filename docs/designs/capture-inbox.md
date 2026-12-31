# Design: Capture Inbox (kill the CSV loop)

Status: APPROVED (2026-10-04)

The sections up to Success Criteria are the original design. "Engineering decisions" and "Design decisions" below amend it, and win where they differ: for example, matching lives in `backend/statements.py`, not `backend/reconcile.py`, and slice 5 is cut.

## Problem Statement

Every transaction reaches monai through BudgetBakers Wallet today: the owner types each purchase into the Wallet phone app on the spot, then exports a CSV and imports it. The goal is to delete Wallet entirely and make monai the only ledger, fed by:

- **bank and e-wallet history exports**, weekly or monthly, from several institutions in mixed formats (CSV, XLSX, PDF);
- **receipt photos and short text messages sent from Discord** on the phone;
- **Claude / Codex through the monai MCP server**, which today exposes read tools only;
- **monai chat**, which already proposes writes.

The owner's constraint: "make sure that the UX is the same if we're adding from discord chat, claude/codex, or monai chat."

## What Makes This Cool

- Capture happens wherever you already are: the phone right after paying, a Claude conversation, monai chat. It always produces the same card with the same actions.
- Statements stop being imports. They become a reconciliation diff: "41 cleared, 3 you never logged, 1 possible duplicate, 1 transfer pair."
- LLM-read numbers can't be one-tap approved unless they pass arithmetic invariants printed on the statement itself. The invariants catch most misreads, not all (see premise 3).
- The Discord bot reaches localhost without exposing anything. It makes an outbound connection to Discord's gateway, so monai stays bound to `127.0.0.1`.

## Constraints

- monai binds to `127.0.0.1` only (Phase 30 guard rejects `0.0.0.0`); no public endpoint, no tunnel.
- Correctness by construction: the LLM selects parameterized operations, never emits SQL; agent writes are confirmed, validated, audit-logged proposals.
- Repo is public: tests and fixtures use synthetic rows only; real exports stay local and gitignored (`report_*.csv` precedent).
- Single currency (IDR) for spending.
- Code facts this design must change:
  - `Transaction` (`backend/models.py:130`) has no provenance columns: nothing records where a row came from or whether a statement confirmed it.
  - Proposal TTL is a global 15 minutes (`backend/tools.py:720`, enforced at `backend/main.py:1556`). That's too short for "snap at lunch, approve after dinner" and for weekly batches.
  - `POST /proposals/{id}/confirm` (`backend/main.py:1535`) requires the API key **and** the per-proposal token. The token is returned only to the session that created the proposal and is never serialized by `GET /proposals`. So today only the originating channel can confirm.
  - MCP registers only `READ_TOOL_NAMES` (`backend/mcp_server.py:82`, D-03). It is mounted at `/mcp` behind the same `MONAI_API_KEY` (`backend/main.py:202`), so every MCP client config holds that key.
  - `backend/importer.py` is Wallet-specific and has no dedup.
- The gates below protect against MCP-only clients and remote Discord users. The Next.js proxy adds keys only for a signed-in session (D13), but an agent with shell access on the host can still read secrets there, so no gate here covers it.

## Premises (agreed)

1. **Capture first, statement clears.** Rows from Discord, Claude/Codex and monai chat are approved into the ledger as **uncleared**. A statement import marks matching rows **cleared**, proposes rows you never logged, and flags likely duplicates. If a match's amounts disagree, the bank's amount wins, but only after you accept that match (see Matching). *(Revised after the second opinion; the original said statements come first and receipts enrich them.)*
2. **Every new channel produces proposals.** Discord, MCP, statement imports and monai chat never write directly. They all use the same `proposals` table, validation and audit log. Existing direct REST writes (UI manual entry, Wallet `POST /import`) stay direct until the Wallet cutover and set `source` like everything else.
3. **Invariants gate LLM output.** An LLM-extracted batch is one-tap approvable only if **all** of these hold: the statement prints opening and closing balances and opening + rows = closing; the row count equals the printed count when one is printed; every row date falls inside the statement period; and every row's running balance matches when the export prints one. A batch with no printed balances is always flagged; there is no fallback to monai's own balance. **Not caught when there's no per-row running balance:** amounts swapped between rows, offsetting misreads, and descriptions attached to the wrong row. The card says which invariants ran ("sum only" vs "running balance verified").
4. **Discord bot is outbound-only.** It runs on the monai host and accepts input (text, photos, button presses) only from the owner's Discord user ID, in DMs only. Other senders are ignored and logged. Accepted trade-off: whoever controls the owner's Discord account can create and approve writes.
5. **MCP can't self-approve.** MCP gains `propose_*` tools, `reject_proposal(id)`, and `confirm_proposal(proposal_id, code)`. The code is displayed only in monai-controlled channels (monai Inbox, Discord). MCP results never contain the proposal token, the code, or the approver key.
6. **Wallet history stays.** Existing rows are backfilled as cleared legacy rows. Statements overlapping them match and skip instead of inserting.
7. **One card everywhere.** The backend renders a single canonical card. Each channel shows it natively: monai chat card, Discord embed + buttons, MCP text result. **Capture cards** are identical in fields and wording across channels. **Batch cards** show the same summary everywhere (counts, invariant status, warnings), with per-row review only in the Inbox. Acting in one channel updates the others. Accepted exception: in MCP, Approve takes a code from a trusted channel (see Approval).

Vocabulary: **pending / confirmed / rejected / expired / superseded / locked** are proposal states. **uncleared / cleared** are transaction states (awaiting / confirmed by a statement, or legacy).

## Mechanics

### Provenance schema (migration, slice 1)
- `transactions`: `source` (`legacy` | `wallet_csv` | `ui` | `chat` | `mcp` | `discord` | `statement` | `adjustment` | `investment`), `cleared_at` (nullable), `external_ref` (nullable), `statement_desc` (nullable text, the bank's own description), `statement_batch_id` (nullable FK to the confirming proposal).
- `proposals`: `channel` (where it was created), `supersedes_id` (nullable), `code_hash` (nullable), `failed_attempts` (int, default 0). New statuses `expired`, `superseded`, `locked`.
- Backfill: every existing transaction gets `source='legacy'` and `cleared_at = migration time`. It only fills new NULL columns, never changes or deletes data. Per the project rule, it still ships with a dry-run mode that prints counts first. After the backfill, `source` is NOT NULL.
- External ref: `sha256(account_id, date, amount, normalized_desc, n)`, where `n` is the occurrence ordinal among identical lines in the same statement. When the export prints a running balance, that replaces `n`. Unique index on `(account_id, external_ref)` where not null. Re-importing the same file reproduces the same refs, and those rows are reported as "already imported", never raised as an IntegrityError.

### Insert paths and their `source` (test: no new row has a NULL or wrong source)
| Path | source |
|---|---|
| `importer.import_csv_text` (Wallet, until cutover) | `wallet_csv` |
| UI `POST /transactions` | `ui` |
| `apply_add_transaction` / `apply_add_transfer` via a proposal | the proposal's `channel` (`chat` / `mcp` / `discord`) |
| balance adjustments | `adjustment` |
| funded buy/sell and investment transfer counter-legs | `investment` |
| `import_batch` inserts | `statement` (born cleared) |

New captures start uncleared. `adjustment`, `investment` and `statement` rows start cleared. Accounts flagged `statement_less` (e.g. Cash) never expect clearing and never appear in Unmatched.

### Matching (`backend/reconcile.py`, pure function)
`match(statement_rows, candidates) -> {matched, already_imported, new, ambiguous, transfers}`

- **Candidates:** every row in the statement's account within the period ± window: uncleared rows (to clear), cleared statement rows and legacy rows (to skip).
- **Matched** (auto-accept): exact amount, date within the window (default ±3 days, set by the Assignment), best fuzzy-description score, a unique best candidate, and the candidate is uncleared.
- **Already imported** (skip): same `external_ref`, or an exact-amount, in-window match against a cleared statement row or legacy row. This covers overlapping weekly and monthly exports and the same period arriving as CSV and as PDF.
- **Ambiguous** (never auto): two or more candidates; amount within tolerance but not exact (`|Δ| ≤ max(1%, 5,000 IDR)`, e.g. a fee folded in); possible many-to-one. The card shows both amounts and offers "accept match (bank amount wins)", "treat as new", or "skip".
- **New:** no candidate.
- **Field precedence on clear:** amount ← statement (only exact matches or accepted ambiguous ones); date ← capture (purchase time; the posting date stays in `statement_desc` context and the audit log); merchant, category, notes ← capture; `statement_desc` ← statement. Every overwrite shows on the card and is audit-logged with before/after.
- **Non-IDR rows** are flagged and the batch loses one-tap approval. They're never summed into an invariant unconverted.
- **Transfers:** a row classified as a transfer looks for its counter-leg in the other account (uncleared or cleared, within the window). Found: clear this leg and link `transfer_pair_id`. Not found: create both legs through `apply_add_transfer`, with the other account's leg uncleared, so that account's statement later clears it instead of inserting. Synthetic tests cover both orderings.

### Batch review and apply
- Each batch row stores a decision in the proposal payload: matched and new default to accept; ambiguous defaults to unresolved. The Inbox edits decisions per row (accept / skip / edit fields) via `PATCH /proposals/{id}/rows` (approver key). Each edit re-runs the invariants.
- A batch can be approved only when no row is unresolved. Skipped rows are recorded in the audit log. There is no other partial apply.
- **Re-validation on approve:** confirm re-runs `reconcile.match` against current ledger state. If the result differs from the stored one (a matched row edited or deleted, a new capture appeared), the approve returns 409 and the proposal is superseded by a fresh one with the new diff. Proposals that reference an existing row (enrichment, supersede) carry the row's `before` snapshot and fail on mismatch the same way.

### Approval (works from any trusted channel)
- New `POST /proposals/{id}/approve` and `/reject`. They require `MONAI_APPROVER_KEY`, a second secret held only by the Next.js server proxy (UI) and the bot, and never placed in any MCP client config. Same checks as confirm: `SELECT … FOR UPDATE`, status must be pending, not expired. The status check under the row lock is the replay protection. The existing token-based `/confirm` stays for the originating chat session.
- **MCP code:** 6 characters from the Crockford base32 alphabet (30 bits). It is generated per proposal at creation and stored as `code_hash`. It is valid only for that `proposal_id`, only until the proposal leaves `pending` (approved, rejected, expired, superseded), single use. After 5 failed attempts on one proposal, the proposal becomes `locked`: still approvable from the Inbox or Discord, never from MCP. After 20 failed attempts across all proposals in an hour, MCP confirm is disabled until the next hour. Tests: missing code, wrong code, attempt cap, lockout, code absent from every MCP tool result.
- **MCP actions:** Approve = `confirm_proposal(id, code)`. Reject = `reject_proposal(id)` (rejecting is always safe, so no code). Edit = ask the assistant to re-propose, which calls `propose_*` with `supersedes=id`. The old proposal becomes `superseded`, and the code is shown again for the new one.

### Cross-channel status
- `GET /proposals?changed_since=<ts>` returns status changes. Expiry is applied lazily: any read past `expires_at` flips a pending proposal to `expired`.
- The bot polls it every 5 seconds (localhost, cheap) and edits its Discord message on any change: "✓ Approved in monai · 10:14", "Expired", "Superseded by a newer proposal". monai chat cards and the Inbox poll the same endpoint while visible. LISTEN/NOTIFY is the upgrade if polling ever shows up in a profile.
- Per-operation TTL replaces the global 15 minutes: chat captures keep 15 minutes; Discord and MCP captures 48 hours; `import_batch` 7 days.

### Inbox tabs
- **Pending:** proposals with status `pending` or `locked`, any channel except batches.
- **Statement batches:** pending `import_batch` proposals, with per-row review.
- **Unmatched:** uncleared transactions older than 14 days in accounts that expect statements.
- **History:** confirmed, rejected, expired and superseded proposals.

### Channel rendering
- `render_card(proposal) -> dict` is the only place card content is decided. Renderers: monai React card, Discord embed, MCP text.
- Batch cards outside the Inbox show summary counts, invariant status, warnings and an Inbox link. Discord offers "Approve N matched" only when the batch is one-tap approvable with zero unresolved rows; otherwise "Review in monai".
- Snapshot tests cover each renderer's output for one capture card and one batch card.

### Receipts
- Extract merchant, amount, date and a category guess (no line items, since nothing would consume them).
- Run `reconcile.match` against uncleared rows. A unique match yields an `enrich_transaction` proposal, which may change merchant, category and notes only, never amount or date. Anything else yields a new capture proposal.

## Recommended Approach

**Shipped in slices, each usable on its own.** Mechanics above define the details.

**Slice 1: Reconcile core + minimal Inbox** (no new services)
- Provenance migration with dry-run backfill; `source` set on every insert path.
- `backend/reconcile.py` + `test_reconcile.py` (synthetic rows: exact, near-amount, identical lines, overlapping re-import, cross-format re-import, both transfer orderings).
- `backend/parsers/` with one deterministic parser for the highest-volume account, plus the invariants.
- `import_batch` operation with per-row decisions and re-validation on approve; per-operation TTL; lazy expiry.
- `POST /import/statement`; approver key + `/approve` / `/reject`; `PATCH /proposals/{id}/rows`.
- Minimal `/inbox` page: Pending and Statement batches tabs, per-row batch review, MCP codes displayed on pending MCP cards.
- MCP: `propose_add_transaction`, `reject_proposal`, `confirm_proposal(id, code)` with the attempt cap.

**Slice 2: One card, three channels**
- `render_card` + per-renderer snapshot tests; the monai chat card and Inbox move onto it.
- `bot` service in docker-compose (`discord.py`, outbound gateway, host network like `backend`). It accepts only owner DMs. Text capture ("kopi 35k gopay") goes through the existing agent with propose-only tools, then the bot posts the card with buttons that call `/approve` / `/reject` with the approver key. Edit opens a Discord modal limited to amount, account, category, merchant and date, producing a superseding proposal. MCP codes are also sent as a DM.
- `changed_since` polling for cross-channel status; Unmatched and History tabs.

**Slice 3: Any file, any receipt**
- LLM extraction (configured LlamaIndex provider, vision-capable model) for statement files with no deterministic parser, behind premise 3's invariants.
- Receipt photos via Discord: `enrich_transaction` or a new capture.

**Slice 4: Wallet cutover**
- Import the latest Wallet export and the overlapping statement once. Confirm the duplicate check (Success Criteria) returns zero, then stop using Wallet. `wallet_csv` and the direct import path can then be retired.

Ruled out during the session: approving in Claude by trusting the client's tool-permission prompt (an "always allow" setting would let an agent approve its own write); MCP propose-only with no confirm tool. The chosen code-confirm still makes you glance at Discord or the Inbox, but the decision stays inside the conversation.

## Open Questions

- **Date window and tolerance values** depend on real settlement behavior (QRIS lag, e-wallet top-ups as one bank row, admin fees). The Assignment answers them; the defaults above are placeholders.
- **Vision model:** is the local Ollama default good enough for receipts and PDFs, or does slice 3 need the Claude provider? Measure on synthetic samples before committing.
- **Same-amount collisions:** auto-match could clear a different purchase of the same amount in the window (two 35k coffees, only one captured). Totals stay right but the wrong row is marked cleared. Revisit once the Assignment shows real collision rates.

## Success Criteria

- Wallet app uninstalled, and a full calendar month recorded entirely through the new channels.
- A monthly statement import for the main account takes under 5 minutes, from export to approved batch.
- **Zero duplicates after cutover:** a committed read-only check (`backend/checks/duplicates.py`) runs `reconcile.match` pairwise within each account, over rows where at least one is not statement-sourced, and returns zero pairs that would auto-match.
- Capture cards render identically in monai chat, Discord and MCP; batch cards render the same summary. Verified by per-renderer snapshot tests.
- No MCP tool can apply a write without a code from a trusted channel. Tests cover missing and wrong codes, the attempt cap and lockout, code/token/key absence from MCP results, and the absence of any MCP tool that applies a write unconditionally.
- An LLM-extracted batch failing any premise-3 invariant cannot be one-tap approved.

## Distribution Plan

The existing Docker Compose deployment covers it. Slice 2 adds a `bot` service to `docker-compose.yml`. The Discord bot token, owner user ID and `MONAI_APPROVER_KEY` live in `.env` like the existing keys. Per project memory, rebuild with `docker compose up -d --build` before any live UAT.

## Next Steps

1. Do the Assignment below; let its numbers set the reconcile window and tolerance.
2. Slice 1 in this order: migration (dry-run first) → `reconcile.py` + tests → first parser + invariants → `import_batch` + approve/reject + per-op TTL → minimal `/inbox` → MCP propose/reject/confirm.
3. Slice 2: `render_card` + snapshots → `bot` service → status polling → remaining Inbox tabs.
4. Slice 3, then slice 4 cutover.

## The Assignment

Before writing any code: export last month's transaction history for your busiest bank account from the bank app. Line it up by hand against the same month already in monai (from Wallet). Count how many rows needed a date shift, how many were many-to-one (one bank row = several of your entries, or the reverse), and how many were fees you never logged. Those three counts set reconcile's date window and amount tolerance, and decide whether many-to-one handling is needed in slice 1. Keep the export local; never commit it.

## Engineering decisions

IDs are kept because the tasks and `TODOS.md` refer to them. An `R2-n` in brackets is the review point a decision settles.

**D1: Scope.** Slices 1-4. Slice 5, notification forwarding, is cut to `TODOS.md`.

**D2: Structure.** `backend/statements.py` (matching, invariants, parser registry, duplicate check), `backend/cards.py` (`render_card`), and `backend/discord_bot.py` run as a second compose service from the backend image, with `discord.py` in `backend/requirements.txt`.

**D3: Backup gate.** Slice 4 gains a prerequisite: the TODOS.md backup rotation (scheduled pg_dump, 7 daily + 4 weekly) ships and one restore is verified before cutover. Slices 1-3 unaffected.

**D4 (R2-14): MCP reject and supersede.** MCP reject_proposal and supersedes accept only proposals with channel='mcp' and operation in {add_transaction, add_transfer, enrich_transaction}; any other proposal returns a refusal pointing to monai or Discord. One server-side check plus a test for each refused case (import_batch, other channel).

**D5: Discord agent tools.** Discord agent runs (text and receipt) get the 16 read tools plus propose_add_transaction, propose_add_transfer and propose_enrich_transaction only; monai chat keeps the full TOOLS registry. Per-channel tool filter in the agent builder plus a test that a destructive request from the discord channel yields no proposal.

**D6: Bot boundary.** The bot holds only the Discord token and MONAI_APPROVER_KEY, never DB credentials, and imports no backend modules. It calls POST /query-stream with channel=discord, plus /approve, /reject and GET /proposals?changed_since on 127.0.0.1:8001. /query-stream gains a channel parameter (default chat) that selects the D5 tool filter server-side and stamps proposals.channel.

**D7 (R2-12): Wallet import during the transition.** New `wallet_cutoff_date` setting. POST /import inserts only rows dated on or after the newest legacy/wallet_csv row's date and before the cutoff, and skips exact (account, date, amount, merchant) repeats. The owner sets the cutoff the day Discord capture starts. The slice 4 final Wallet import uses the same window. Tests cover an overlapping re-import (zero new rows), rows after the cutoff (ignored), and same-day boundary rows (kept once). The importer is retired at slice 4.

**D8 (R2-6): Invariant gate.** Every import_batch, deterministic or LLM-extracted, runs the premise-3 invariants and is one-tap approvable only when all of them pass. The card shows which invariants ran. Premise 3 and the matching Success Criterion now apply to all batches. Test: a deterministic-parser fixture with a shifted column fails the sum check and loses one-tap approval.

**D9 (R2-8): Transfers.** New transfer_rules table (account_id, description pattern, counterpart account_id), editable in Settings. Statement rows matching a rule are transfers to the rule's counterpart account. Every batch row offers "pair with account X" and "remember for '<pattern>'", and the second creates a rule. The counter-leg mechanics are below. Tests cover the rule-matched pair, an existing unpaired counter-leg linked, a plain-row counter-leg showing as ambiguous, and a missing counter-leg creating both legs.

Counter-leg mechanics: if the counter-leg exists as an unpaired transfer row, link it and insert this leg cleared; if it exists as a plain income/expense row, the row is ambiguous with "pair and convert" or "keep separate"; if absent, create both legs (other leg uncleared, per C-1).

**D10 (R2-19): Unmatched rows.** The Unmatched tab gets two row actions. "Mark cleared" requires a reason (never posted / cash / other note) and is applied through the approve path with an audit entry. "Open" launches the existing TransactionModal for edit, move or delete. Tests: mark-cleared without a reason is rejected, and a cleared row leaves Unmatched with its reason in the audit log.

**D11: Regression contract.** The contract below, enforced by backend pytest (existing suites pass with added source assertions; test_mcp_no_write_tools replaced by test_mcp_write_surface_is_exactly_curated; tool-surface snapshot regenerated and diff-reviewed) and by the TODOS "Chat approve-flow Playwright spec", extended to Inbox approve (a statement batch and an MCP capture each land in Records). The spec runs on a temporary config on a free port and never uses :3001.

- Preserve: chat proposals confirm with their token exactly as today (single use, 15 min TTL, 401 wrong token, 409 replay, audit rows); REST POST /transactions, transfers, funded buy/sell and balance adjustments write the same rows as today plus a `source` value; monai chat agent keeps the full TOOLS registry; the 16 MCP read tools return identical results (test_mcp_read_parity).
- Intentional changes: /confirm refuses channel≠chat (403); MCP surface becomes exactly 16 reads + propose_add_transaction, propose_add_transfer, propose_enrich_transaction, reject_proposal, confirm_proposal; Wallet import inserts only inside the D7 window; Discord channel gets capture tools only.
- Acceptance: existing test_proposals.py and test_write_endpoints.py pass unchanged except added `source` assertions; `test_mcp_no_write_tools` is replaced by `test_mcp_write_surface_is_exactly_curated` (fails on any extra write tool); `test_tool_surface_snapshot` regenerated and diff-reviewed (per project memory "chat tool dual registration").

**D12: LLM evals.** backend/evals/agent_eval.py gains 6 capture-phrasing cases (five assert one add_transaction proposal with exact amount and account; the missing-account case asserts the agent asks instead), 2 channel=discord destructive-request cases asserting no proposal, and, in slice 3, 4 synthetic receipt-image cases with expected merchant, amount and date. All use synthetic ZZEval data on monai_test and stay opt-in.

**D13: Proxy hardening.** Shipped separately: the proxy requires a signed-in session before it adds any key.

### C-1: Approval and schema corrections
- **MCP token leak:** the chat propose tools return the proposal token, and `/confirm` needs only the API key and that token, so reusing them on MCP would let a client self-confirm (premise 5). MCP tools are separate wrappers that return only the card and proposal id; `/confirm` (token path) refuses any proposal whose `channel != 'chat'`. Tests: token absent from MCP results; `/confirm` with a valid token on an `mcp`/`discord`/`upload` proposal → 403.
- **R2-9 channels and cleared states:** `proposals.channel ∈ {chat, mcp, discord, upload}` (`upload` = statement file). Rows inserted after the migration start uncleared when `source ∈ {ui, chat, mcp, discord, wallet_csv}` and cleared when `source ∈ {statement, adjustment, investment}`. An `import_batch` transfer counter-leg created in another account gets `source='statement'`, uncleared, so that account's statement clears it later.
- **R2-10 statement_less:** slice 1 migration adds `accounts.statement_less BOOLEAN NOT NULL DEFAULT false`; no automatic backfill (the owner flags Cash-like accounts); toggle lives in Settings → Accounts edit.
- **R2-13 lockout carry:** a superseding proposal inherits `failed_attempts` and `locked` from the one it replaces; MCP cannot supersede a `locked` proposal. Added to the lockout tests.
- **R2-15 locked expiry:** lazy expiry applies to `pending` and `locked`; `/approve` treats an expired locked proposal as expired (410).
- **R2-16 status timestamp:** add `proposals.status_changed_at` (set on create and every transition, including lazy expiry and supersede); `GET /proposals?changed_since=` first expires every pending/locked row past `expires_at`, then filters on `status_changed_at`.
- **R2-18 button label:** Discord one-tap reads every effect, e.g. "Approve: 41 clear · 3 new · 2 skip"; no button that understates writes.
- **R2-20 non-IDR rows:** cannot be accepted until the row carries an IDR amount (the statement's settled IDR value or a manual edit); otherwise skip only.
- **R2-21 migration arming:** the provenance backfill only fills new NULL columns, so it runs directly (no dry-run/arming flag; the project's arming rule covers destructive migrations, cf. `alembic/versions/013_cleanup_e2e_rows.py` `MONAI_CLEANUP_013_APPLY`). `source` gets NOT NULL in the same migration after the fill.

### C-2: Matching corrections
- **R2-1 candidate set:** every row in the statement's account within period ± window, any source. "Already imported" matches against any cleared row (statement, legacy, or a capture cleared by an earlier statement). Test: capture → clear with weekly CSV → re-import overlapping monthly PDF → zero new rows.
- **R2-2 one-to-one assignment and precedence:** score all (statement row, candidate) pairs; assign greedily by descending score so each ledger row pairs with at most one statement row. Precedence per statement row: same `external_ref` → already_imported; exact amount + window + unique best uncleared candidate → matched; exact amount + window + unique best cleared candidate → already_imported; two or more best candidates or near-amount → ambiguous; none left → new. Test: two identical statement lines vs one existing row → one paired, one new.
- **R2-3 on clear:** write the statement line's `external_ref`, `statement_batch_id` and posting date onto the cleared row (new nullable column `transactions.posted_date`), so later re-imports hit the exact `external_ref` path and settlement lag stays queryable.
- **R2-5 invariant inputs:** invariants run over every parsed statement row (including already_imported and skipped) using extracted values, computed once at extraction and stored; Inbox edits change only the value applied, never the checked value. Edited rows show "edited from <extracted>" on the card.
- **R2-7 supersede carry:** when re-validation supersedes a batch, per-row decisions carry over keyed by `external_ref` for rows whose match is unchanged; changed rows reset to unresolved and are highlighted on the new card.
- **R2-11 receipts:** match against cleared and uncleared rows; a unique match → `enrich_transaction` (merchant, category, notes only); ambiguous → card offers "enrich <row>" or "new"; none → new capture.
- **R2-17 many-to-one:** until the Assignment defines split semantics, a possible many-to-one row offers only "treat as new" and "skip".
- **Source threading:** each insert path passes `source` explicitly (proposal payloads carry it from `proposals.channel`); no DB default after the NOT NULL, so a forgotten path fails loudly in tests instead of mislabeling rows.
- **Inline diagram:** `backend/statements.py` module docstring carries the precedence ladder above as an ASCII diagram, updated with the code.

### C-3: Duplicate check (R2-4)
Over rows created on or after `wallet_cutoff_date` (D7), within one account, report pairs that `statements.match` would auto-pair (exact amount, in window, unique best) **unless** both rows carry distinct `external_ref` values (two genuine statement lines). Legacy rows are excluded. Committed as `statements.duplicate_check()` with a synthetic test: two genuine identical statement lines → 0 pairs; a Discord capture plus an uncleared re-entry of the same purchase → 1 pair.

### C-4: Performance and bounds
- **bulk candidate fetch:** `statements.match` loads candidates with one query per batch (`account_id = :acc AND date BETWEEN :start - window AND :end + window`), served by the existing `transactions.account_id` and `transactions.date` indexes (`backend/models.py`, `index=True` on both). Never one query per statement row. Matching is in memory, O(rows × candidates), at single-user scale ~10²-10³ each per batch.
- **poll indexes:** the 5 s `changed_since` poll (≈17k requests/day, localhost) runs a lazy-expiry `UPDATE proposals SET status='expired' WHERE status IN ('pending','locked') AND expires_at < now()` then a filter on `status_changed_at`; add an index on `proposals.status_changed_at` and a partial index on `expires_at WHERE status IN ('pending','locked')`. Proposal table size is unbounded over years but tiny (≈10³/yr).
- **upload bound at the trust boundary:** `POST /import/statement` rejects files over 10 MB or PDFs over 50 pages with a clear 413/422 before parsing or LLM extraction; values in settings, not hardcoded.
- **non-blocking bot I/O:** `discord_bot.py` calls the backend with an async HTTP client and a 120 s timeout on `/query-stream`, so a slow LLM never blocks discord.py's event loop (a blocked loop misses gateway heartbeats and disconnects). On timeout the bot replies "monai is slow, try again" instead of going silent.

### Not in scope
- **Slice 5 notification forwarding:** cut (D1). It's a P3 TODO and depends on the bot.
- **Many-to-one split semantics:** waits for the Assignment's counts. Until then, those rows offer only new or skip (C-2).
- **LISTEN/NOTIFY push:** 5 s polling is enough at single-user scale. Push is the upgrade if a profile ever shows the polling.
- **Non-IDR statement rows:** they need an IDR amount (C-1).

### Diagrams

System (after slices 1-4):
```
  phone (Discord DM) ──► Discord gateway ◄── discord_bot.py (compose svc, backend image, no DB creds)
                                                 │ HTTP 127.0.0.1:8001 (approver key)
  Claude/Codex ──stdio/mcp-remote──► /mcp ───────┤ curated: 16 reads + propose_add_transaction,
                                                 │ propose_add_transfer, propose_enrich_transaction,
                                                 │ reject_proposal(own captures), confirm_proposal(id, code)
  browser ──► Next proxy :3001 (API key + approver key) ──► backend :8001
                                                 │
                     ┌───────────────────────────┴───────────────────────────┐
                     │ /query-stream(channel) → agent (channel tool filter)   │
                     │ /import/statement → statements.py (parse → invariants  │
                     │      → match → transfers) → import_batch proposal      │
                     │ /proposals approve|reject|rows|changed_since           │
                     │ cards.render_card → chat card | Inbox | Discord | MCP  │
                     └───────────────────────────┬───────────────────────────┘
                                                 ▼
                       Postgres: transactions(+source, cleared_at, external_ref, posted_date,
                       statement_desc, statement_batch_id) · proposals(+channel, code_hash,
                       failed_attempts, supersedes_id, status_changed_at) · accounts(+statement_less)
                       · transfer_rules
```

Proposal states:
```
            create (channel, code_hash if mcp)
                    │
                    ▼
   ┌──────────── pending ─────────────┐
   │   5 bad MCP codes │              │ expires_at passed (lazy, also from locked)
   │                   ▼              ▼
   │                locked ───────► expired
   │   approve (approver key; MCP: valid code; chat: token)
   ▼          re-validate ── drift ──► superseded ──► new pending (decisions + lockout carried)
 confirmed            │
                      └─ ok ─► apply payload + audit (single commit)
 rejected ◄── reject (any trusted channel; MCP only its own captures)
```

Statement batch pipeline (lives as an inline docstring diagram in `backend/statements.py`):
```
file ─► size/page bound ─► parse (deterministic | LLM, slice 3) ─► rows[extracted]
     ─► invariants over ALL rows (sum, count, period, running balance) ─► stored result
     ─► candidates: one query (account, period ± window, any source)
     ─► match: external_ref → already_imported | exact+unique uncleared → matched
               | exact+unique cleared → already_imported | ≥2 best / near amount → ambiguous
               | many-to-one → ambiguous(new/skip) | none → new   (one-to-one, greedy by score)
     ─► transfers via transfer_rules (D9) ─► import_batch proposal (per-row decisions)
```

### Failure modes
| Path | Realistic failure | Handling / test | User sees |
|---|---|---|---|
| Statement parse | Bank changes export columns | invariants fail → no one-tap (D8); shifted-column test | Flagged batch, clear reason |
| LLM extraction (slice 3) | Offsetting misreads with no running balance | invariant gate + "sum only" disclosure (premise 3) | Card says which checks ran; rows reviewed by eye |
| Matching | Two same-amount purchases in window | one-to-one + ambiguity on ties (C-2); identical-lines test | Ambiguous row, not a silent merge |
| Re-import | Weekly then monthly, CSV then PDF | already_imported via external_ref or cleared match; overlap test | "N already imported" |
| Approve | Ledger changed since review | re-validate → 409 + superseded with carried decisions; drift test | New card with changed rows highlighted |
| MCP | Agent brute-forces code | 5-fail lock, 20/h global, lock carried on supersede; tests | Locked card, approve in Inbox/Discord |
| Discord bot | Gateway disconnect or crash | compose `restart: unless-stopped` (copy from backend service); persistent views re-registered on start | Bot offline in Discord; buttons work after restart |
| Discord bot | LLM slow | async client, 120 s timeout, reply on timeout (C-4) | "monai is slow, try again" |
| Expiry | Proposal expires while away | lazy expiry before changed_since; test | Discord message edits to "Expired" |
| Wallet import | Rows typed in Wallet after cutoff | D7 window; response reports skipped count | Import result shows skipped rows |
| Migration | Backfill fails on boot | additive fill, container fails loudly; migration test | Backend won't start, error in logs |

## Implementation Tasks
The checkboxes were never kept up to date; check the code before starting a task.

- [ ] **T1 (P1, human: ~1 day / CC: ~30 min)** — schema — Provenance migration: transactions(source NOT NULL, cleared_at, external_ref + partial unique index, posted_date, statement_desc, statement_batch_id), proposals(channel, code_hash, failed_attempts, supersedes_id, status_changed_at + indexes), accounts.statement_less, transfer_rules; additive backfill (legacy, cleared)
  - Surfaced by: C-1 (R2-9/10/16/21), C-2 (R2-3), C-4, D9
  - Files: alembic/versions/015_*.py, backend/models.py
  - Verify: migration test on monai_test; `\d transactions` shows NOT NULL source
- [ ] **T2 (P1, human: ~2 days / CC: ~1.5 h)** — matching — backend/statements.py: parser registry + first deterministic parser, invariants over all rows, one-query candidates, one-to-one greedy match with precedence, transfer_rules, duplicate_check, docstring diagram
  - Surfaced by: C-2 (R2-1/2/5/17), D8, D9, C-3, C-4
  - Files: backend/statements.py, backend/tests/test_statements.py
  - Verify: pytest backend/tests/test_statements.py (identical lines, overlap, cross-format, shifted column, non-IDR, transfers ×4)
- [ ] **T3 (P1, human: ~1.5 days / CC: ~1 h)** — proposals — import_batch + enrich_transaction ops, per-op TTL, lazy expiry, approve/reject (approver key), PATCH rows, changed_since, re-validation with decision carry, /confirm channel refusal, explicit source on every insert path, POST /import/statement with size bound
  - Surfaced by: C-1 (token leak, R2-13/15/16), C-2 (R2-7, source), D8, C-4, D11 contract
  - Files: backend/main.py, backend/tools.py, backend/auth.py, backend/writes.py, backend/schemas.py
  - Verify: pytest test_proposals.py (existing + new), test_write_endpoints.py with source assertions
- [ ] **T4 (P1, human: ~0.5 day / CC: ~20 min)** — wallet — D7 window in POST /import (cutoff setting, on-or-after newest legacy/wallet_csv date, exact-repeat skip, skipped count in response)
  - Surfaced by: R2-12 / D7
  - Files: backend/importer.py, backend/settings.py, backend/main.py
  - Verify: pytest importer tests: overlap → 0, after cutoff ignored, boundary kept once
- [ ] **T5 (P1, human: ~0.5 day / CC: ~30 min)** — mcp — curated MCP wrappers (no token/code/key in results), confirm_proposal(id, code) with lockout + global cap, reject/supersede scoped to own captures; replace test_mcp_no_write_tools; regenerate tool-surface snapshot
  - Surfaced by: C-1 token leak, D4, D11 contract
  - Files: backend/mcp_server.py, backend/tests/test_mcp.py, backend/tests/agent_tool_surface.json
  - Verify: pytest test_mcp.py; snapshot diff reviewed
- [ ] **T6 (P1, human: ~1.5 days / CC: ~1 h)** — ui — /inbox (Pending, Statement batches with per-row review, MCP codes, Unmatched with Mark cleared + Open, History), Settings toggles (statement_less, transfer_rules, wallet_cutoff_date), proxy injects approver key
  - Surfaced by: D10, D9, C-1 (R2-10), premise 7
  - Files: ui/app/inbox/page.tsx, ui/app/settings/*, ui/app/api/[...proxy]/route.ts
  - Verify: Playwright spec (T9)
- [ ] **T7 (P2, human: ~1 day / CC: ~40 min)** — cards — backend/cards.py render_card + per-renderer snapshots; monai chat card moves onto it
  - Surfaced by: premise 7, R2-18 label rule, D11 contract
  - Files: backend/cards.py, ui/app/chat/*, backend/tests/test_cards.py
  - Verify: pytest test_cards.py snapshots; Playwright chat approve
- [ ] **T8 (P2, human: ~1.5 days / CC: ~1 h)** — bot — backend/discord_bot.py as compose service (backend image, restart: unless-stopped), owner-DM only, HTTP-only to backend with channel=discord, persistent views, 5 s changed_since poll + message edits, async client with 120 s timeout reply, MCP code DMs
  - Surfaced by: D5, D6, C-1 (R2-18), C-4, premise 4
  - Files: backend/discord_bot.py, backend/requirements.txt, docker-compose.yml, backend/query.py (channel filter)
  - Verify: pytest for channel filter + sender check; manual UAT on a real DM after `docker compose up -d --build`
- [ ] **T9 (P2, human: ~1 day / CC: ~45 min)** — e2e — Playwright approve spec: chat card, statement batch and MCP capture each land in Records (temp config, free port, real chromium path)
  - Surfaced by: D11
  - Files: ui/e2e/approve-flow.spec.ts, temporary untracked playwright config
  - Verify: npx playwright test approve-flow on the temp config
- [ ] **T10 (P2, human: ~0.5 day / CC: ~25 min)** — eval — agent_eval.py: 6 capture phrasings, 2 discord destructive requests; 4 synthetic receipts in slice 3
  - Surfaced by: D12
  - Files: backend/evals/agent_eval.py
  - Verify: `env -u DATABASE_URL .venv/bin/python -m backend.evals.agent_eval --case N`
- [ ] **T11 (P1 gate, human: ~0.5 day / CC: ~20 min)** — ops — backup rotation (7 daily + 4 weekly pg_dump) and one verified restore before slice 4
  - Surfaced by: D3
  - Files: TODOS.md item; ops script or compose service
  - Verify: restore a dump into a scratch DB and compare row counts

## Design decisions

The "paper" tokens in `ui/app/styles.ts` are the design system.

**1A — Batch review layout (approved, 1A):** grouped by what needs you.
```
┌ /inbox › Statement batches › Bank A · 1–30 Sep ───────────────────────────────┐
│ Bank A · 1–30 Sep 2026                         Checks: ✓ Balance verified        │  ← serif title; checks line
│ ⚠ 2 need a decision →                                                         │  ← jump link, only if >0
├────────────────────────────────────────────────────────────────────────────────┤
│ NEEDS DECISION (2)            expanded                                          │
│   12 Sep  KOPI CONTOH  35,000   ↔ 2 possible rows   [match A] [match B] [new] [skip]
│ NEW (3)                       expanded                                          │
│ TRANSFERS (1)                 expanded                                          │
│ CLEAR (39)                    collapsed  ▸                                      │
│ ALREADY IMPORTED (1)          collapsed  ▸                                      │
├────────────────────────────────────────────────────────────────────────────────┤
│ sticky:  [Approve: 39 clear · 3 new · 1 transfer]   Reject batch               │  ← disabled + "2 still need a decision" until 0
└────────────────────────────────────────────────────────────────────────────────┘
```
Each row: statement line (date, `statement_desc`, amount) beside its ledger match; overwrites shown as `before → after`; edited rows show "edited from <extracted>". Date order holds within a group.

**2A — Inbox placement (approved, 2A):** sidebar item "Inbox" between Records and Chat (`ui/app/components/Nav.tsx` items list), with a count badge = pending proposals + batch rows needing a decision, hidden at 0, fed by the same `changed_since` poll. The page opens on the first tab with work: Statement batches (if any row needs a decision) → Pending → Unmatched → History. Tab labels carry counts ("Pending 3").

**3A — One state matrix owned by `render_card` (approved, 3A).** `render_card` returns `state` + exact copy; renderers only style. The chat card adopts it: expiry comes from the server `expires_at` (replacing the client `Date.now() + 15 min` at `ui/app/chat/page.tsx:418`), and "Applied successfully." becomes the shared approved copy. The T9 Playwright spec asserts the new wording. Status color uses tokens; how it's applied (border, chip, text) is settled in 10A.

| State | Copy (identical everywhere) | Status token | Live actions | Discord | MCP text |
|---|---|---|---|---|---|
| pending | "Waiting for you · expires in 47 h" (relative, from server) | `ink` | Approve, Edit, Reject | buttons enabled | "Approve: tap in Discord or monai, or tell me the code." |
| pending (mcp) | + "Code K7Q2MX" chip with copy button (Inbox/Discord only, never MCP) | `ink` | Approve, Edit, Reject | code in DM | code never shown |
| approving | "Applying…" | `muted` | none (buttons show spinner, disabled) | buttons disabled | — |
| approved | "✓ Approved · 10:14" (+ " in Discord" / " in monai" / " via Claude" when another channel did it) | `green` | none | message edited, buttons removed | same line |
| rejected | "Rejected · nothing changed" | `muted3` | none | edited | same |
| expired | "Expired · ask again to redo this" | `muted3` | none | edited | same |
| locked | "Locked after 5 wrong codes · approve here" | `ink` on gold-tint pill | Approve, Reject (Inbox/Discord only) | buttons enabled | "Locked; approve it in monai or Discord." |
| superseded | "Replaced by a newer version" + link to the new card | `muted3` | none | edited, links new message | same |
| failed | "Couldn't apply: <reason>" (409 ledger changed → "Ledger changed since you reviewed; see the updated card"; 410 → expired copy; 422 → server message) | `terracotta` | Retry only on network errors | edited with reason | same |
| bot restarted | buttons re-attach (persistent views); stale messages refresh on first poll | — | as state | — | — |

**4A — Empty states (approved, 4A):**
| Tab | Copy | Action |
|---|---|---|
| Pending | "All caught up. Captures from Discord, Claude and chat land here." | none |
| Statement batches | "No statements waiting." + per statement-backed account: "Bank A · last import 30 Sep" | [Upload statement] |
| Unmatched | "Everything you logged has a statement match." | none |
| History | "Nothing decided yet." | none |

**5A — Statement upload flow (approved, 5A; settles account mapping for uploads):**
| Step / state | What you see |
|---|---|
| Entry | Drop zone + [Choose file] at the top of Statement batches (and in its empty state) |
| Account | Required select; prefilled when this file format (parser id or header signature) was last used with an account; [Upload] disabled until chosen |
| Loading | Deterministic: inline "Reading…" (sub-second). LLM/PDF: "Reading page 3 of 12…" with Cancel |
| Error: size | "Over 10 MB (or 50 pages). Export a shorter date range." |
| Error: format | "monai can't read this format yet." (slice 3: offers AI extraction instead) |
| Error: currency | Non-IDR rows are listed in the review as needing an IDR amount (C-1), not a hard error |
| Nothing new | "46 rows, all already imported. Nothing to review." with no batch created |
| Success | Opens the batch review (1A) directly |

**Row-level UI (restating locked eng behavior, no new decision):** a non-IDR row shows the original amount and an inline "IDR amount" field. Accept stays disabled until it's filled, and Skip is always available (C-1). A many-to-one row shows "Looks like one bank line for several entries. Split support comes later." with only [New] and [Skip] (C-2). Unmatched "Mark cleared" opens a reason picker with three options (Never posted · Cash · Other), and the note field is required for Other (D10).

**6A — Backend unreachable (approved, 6A):** after 2 consecutive failed polls, the Inbox shows a top banner, "Can't reach monai · retrying (last update 10:14)". Approve and Reject are disabled until a poll succeeds, and the sidebar badge shows "—". Everything clears automatically on the next good poll.

**7A — Discord capture shape (approved, 7A):** within 1 s of a DM, the bot reacts 👀 and shows typing. The card title is amount-first, "IDR 35,000 · GoPay", and the description reads "Coffee · Kopi Contoh · today 10:12". The fields and wording come from `render_card`; only the arrangement is Discord-shaped. Buttons: Approve uses Discord's success style (green), Edit and Reject use secondary (grey). On the 120 s timeout (C-4), the 👀 is replaced by the reply "monai is slow, try again".

**8A — Missing-account clarification (approved, 8A):** when the agent asks for an account, the bot replies "Which account?" with up to 5 buttons (most-used accounts first, read over HTTP per D6) and "Other…", which accepts typed text. A tap re-runs the capture with that account. Other clarifications stay free-text in the same DM.

**9A — Reconciliation closure (approved, 9A):** after a batch applies, the card shows "Bank A reconciled through 30 Sep · balance matches IDR 1,412,500" with a link to Records filtered to that account and period. If monai's balance at the period end differs from the statement's closing balance, it shows "Bank A reconciled through 30 Sep · monai is IDR 63,000 off the statement" instead, in `terracotta`, with the same link. That way a mismatch is never presented as success. 4A's "last import" line becomes "reconciled through <date>" per account. The batch stores its period end and closing balance (already parsed for the invariants).

**10A — Status treatment (approved, 10A):** state is a small label beside the card title, using the 3A copy and the state token as text color (`green` Approved, `ink` on a gold-tinted pill for Locked, `terracotta` Failed/mismatch, `muted3` Expired/Rejected/Superseded, `ink` pending; colors per 14A). Cards keep the plain `border` hairline. The existing chat `ProposalCard` drops its `borderLeft: 3px solid …` (`ui/app/chat/page.tsx:81`) in the same change. Color never carries state alone, because the words always do.

**11A — Component map onto `ui/app/styles.ts` (approved, 11A):**
| Element | Style |
|---|---|
| Approve, Approve batch (sticky footer) | `btn` (green) |
| Edit, Reject, Review rows, row actions | `btnGhost` |
| Reject batch | `dangerBtn`, with a confirm ("Discard your decisions on 6 rows?") only when the batch has per-row decisions |
| Upload statement | `btnDark` |
| Account select, IDR amount, reason note | `input` + visible `label` |
| Statement batch summary | `card` |
| Pending / Unmatched / History rows | list rows separated by `borderInner` hairlines (no card per row) |
| Source chip (Discord / Claude / monai chat / Upload) | `tintNeutral` background, `muted3` text, `radius.pill` |
| Amounts | tabular numerals (`font-variant-numeric: tabular-nums`), right-aligned |
| Page title "Inbox", batch title | `font.serif` |
| MCP code chip | monospace on `inputBg`, `radius.sm`, copy button |
| Group headers (NEEDS DECISION …) | `label` size/weight, `muted3` color (14A) |

**12A — One vocabulary, owned by `render_card` (approved, 12A):**
- Row classes shown to the user: **clear** (internal: matched) · **new** · **already imported** · **needs decision** (internal: ambiguous, many-to-one, non-IDR) · **transfer**. Actions: accept · skip. Internal class names never appear in copy.
- Check states, exact strings: **"Balance verified"** (sum plus running balance), **"Sum checked (no running balance)"**, **"Off by IDR 63,000"** (failed, with the gap). The same strings appear in Inbox, Discord and MCP.
- Applied consistently to the earlier copy: 1A's group headers use these words, the R2-18 one-tap label reads "Approve: 39 clear · 3 new · 1 transfer", and the premise 3 disclosure "sum only" now reads "Sum checked (no running balance)".

**13A — DESIGN.md gap (approved, 13A: TODO):** recorded in TODOS.md as "Create DESIGN.md via /design-consultation". This plan's scope doesn't change, and `ui/app/styles.ts` stays the source of truth meanwhile.

**14A — Contrast fix (approved, 14A; reopens only the colors in 3A/10A/11A on measured evidence):** measured against `card` #fff and `panel` #f7f5f1, `gold` text is 1.84-2.00:1 and `muted2` is 2.50-2.72:1, both under 4.5:1. Expired, Rejected and Superseded text and the group headers therefore use `muted3` (5.08-5.54:1). Locked uses `ink` text on a gold-tinted pill. `green` (5.50-5.99:1) and `terracotta` (4.61-5.02:1) stay as text colors. The 3A, 10A and 11A references above are updated to match.

**15A — Keyboard and screen readers (approved, 15A):** Inbox tabs are a WAI-ARIA `tablist` (arrow keys move, Enter/Space selects). Batch rows are reachable with Tab. On a "needs decision" row, keys 1-4 choose match A-D, N chooses new and S chooses skip, and a one-line hint above the groups lists these keys. Approve and Reject are never bound to a single key. The focus ring is themed: 2px `green` outline with a 2px offset on every focusable element. State changes (approved elsewhere, expired, superseded, the offline banner) are announced through an `aria-live="polite"` region. Icon-only buttons (copy code, collapse group) carry `aria-label`s. The T9 Playwright spec covers the keyboard resolve-and-approve path.

**16A — Narrow window (approved, 16A):** below 900px viewport width, each batch row stacks the statement line above its ledger match. Tabs and the sticky Approve footer stay, and the sidebar uses its existing collapse. Otherwise the Inbox is desktop-only, and the phone surface is Discord. Because styles are inline objects (project convention), implement this with a small `matchMedia` hook or one rule in `ui/app/globals.css`, not a CSS framework.

**17A — Edit on web surfaces (approved, 17A):** in the Inbox and monai chat, Edit expands the card into the same five fields as the Discord modal: amount, account, category, merchant, date. Each uses `input` with a visible `label`. Save creates a superseding proposal, and the old card shows "Replaced by a newer version" (3A). Lockout carries per C-1. Batch rows edit amount, date and merchant in place through `PATCH /proposals/{id}/rows`, with the "edited from X" marker (C-2). Implementation note: capture supersede from the UI uses a trusted-channel endpoint (approver key), mirroring `/approve`. Fields beyond the five stay in monai chat or Records.

**18A — Transfer rule editor (approved, 18A):** Settings → Transfer rules lists rules as rows (account → counterpart, pattern, matches in the last 90 days). A pattern is plain text matched case-insensitively with "contains", never a regex. The editor previews the statement lines from the last 90 days (`statement_desc`) that the pattern would match, with a count, before Save. "Remember for <pattern>" on a batch row opens this same editor prefilled, so the pattern can be narrowed before saving.

**19A — Wallet cutoff confirmation (approved, 19A):** setting `wallet_cutoff_date` opens a confirmation: "Wallet rows dated on or after 12 Oct will be ignored by imports. Log new spending in Discord, Claude or chat from that day." [Set cutoff] [Cancel]. The wording matches D7's "before the cutoff" window, so rows on the cutoff day are ignored too. The Wallet import screen shows "Cutoff: 12 Oct" and reports "N rows on or after the cutoff were ignored".

**Settings helper text (restating R2-10, no new decision):** the Accounts edit toggle reads "No statements for this account (e.g. Cash)". Its helper line is "Rows here never wait for a statement and never appear in Unmatched."

**NOT in scope (design)**
- Mobile Inbox: the phone surface is Discord (16A). Only a narrow-window rule applies.
- DESIGN.md: deferred to a TODO (13A).
- Revisiting the paper look itself: it's the established v1.1 brand and wasn't reopened. A /design-consultation can question it.

**What already exists (reuse)**
- `ui/app/styles.ts`: tokens plus `btn`, `btnGhost`, `btnDark`, `dangerBtn`, `card`, `input` and `label`, all mapped in 11A.
- `ProposalCard` in `ui/app/chat/page.tsx`: the before→after diff and Approve/Reject flow. It moves onto `render_card`, drops its left stripe (10A) and its client-side expiry (3A).
- `Nav.tsx` items list, which gets an Inbox entry (2A). The sidebar's existing collapse is reused for narrow windows (16A).
- `TransactionModal`, still the editor for Unmatched "Open" (D10). It's not used for proposal Edit (17A).

**Design implementation tasks** (they extend eng tasks T6-T9; effort assumes features ~30x)
- [ ] **DT1 (P1, human: ~1.5 days / CC: ~1 h)** — inbox — /inbox structure and states: grouped batch review with sticky effect-listing footer (1A), sidebar item and badge with first-tab-with-work (2A), empty states (4A), upload flow (5A), offline banner (6A), reconciliation closure (9A), narrow-window rule (16A)
  - Files: ui/app/inbox/page.tsx, ui/app/components/Nav.tsx, ui/app/globals.css
  - Verify: Playwright T9 extended to upload → resolve → approve → closure line; manual check at 850px width
- [ ] **DT2 (P1, human: ~1 day / CC: ~45 min)** — cards — `render_card` state matrix and vocabulary (3A, 12A), status label instead of stripe (10A), contrast tokens (14A), inline 5-field Edit (17A); chat card migrates onto all of it
  - Files: backend/cards.py, ui/app/chat/page.tsx, ui/app/inbox/*
  - Verify: per-renderer snapshot tests cover every 3A state; Playwright asserts the "✓ Approved · HH:MM" copy in chat
- [ ] **DT3 (P2, human: ~0.5 day / CC: ~25 min)** — bot — 👀 plus typing within 1 s, amount-first embed, button styles, timeout reply (7A); account buttons for clarification (8A)
  - Files: backend/discord_bot.py
  - Verify: manual DM UAT (no-account message → buttons → card → approve)
- [ ] **DT4 (P2, human: ~0.5 day / CC: ~25 min)** — settings — transfer rule editor with plain-text pattern and 90-day preview (18A), cutoff confirmation and importer display (19A), statement_less helper text
  - Files: ui/app/settings/*
  - Verify: Playwright: a pattern preview shows its matching count; the cutoff confirm copy appears before save
- [ ] **DT5 (P2, human: ~0.5 day / CC: ~25 min)** — a11y — ARIA tablist, row keys 1-4/N/S, green focus ring, aria-live state announcements, labeled icon buttons (15A)
  - Files: ui/app/inbox/*, ui/app/globals.css
  - Verify: Playwright keyboard-only resolve-and-approve; axe check on /inbox has no contrast violations
- [ ] **DT6 (P3)** — docs — DESIGN.md via /design-consultation (TODOS.md, 13A)
