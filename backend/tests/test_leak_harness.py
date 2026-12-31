"""Two-user leak harness (Phase 48 D-01..D-03), written red before any scoping code.

What it proves, for the viewers A, B, C and D of backend/tests/leak_fixture.py:
  * no token private to another user appears in a response, the viewer's own rows and
    derived totals do, a shared account shows once, and D (who owns and belongs to
    nothing) gets empty lists and zero totals;
  * another user's id answers exactly like an id that does not exist (status and body);
  * a read with no user in context raises.
Expected figures come from the seeded rows (World helpers), never from typed results.

How to classify a new route or tool: add its (METHOD, path) to exactly one of SCOPED_READ
(and give it a case), SCOPED_WRITE (route -> the case ids of test_write_leak_harness.py that
prove it), GLOBAL, SELF, AUTH, ADMIN_ONLY (route -> why only the admin may call it; B must get
403 on it) or PENDING; a read tool goes to SCOPED_TOOLS or GLOBAL_TOOLS, a
write tool to SCOPED_WRITE_TOOLS (tool -> write case ids) or PENDING_TOOLS. An entry that
matches no route or tool fails as stale, and a write case id must exist in WRITE_CASE_IDS.
PENDING carries (phase, reason): the phase that scopes the write (49, 50 or 51). It is empty at
Phase 51 sign-off: ADMIN_ONLY now also guards server settings and category administration, and
the admin-console routes, and ADMIN_TOOLS (tool -> why only the admin may use it) holds the
category propose tools. Phase 50 and 51 are done when no entry is tagged 50 or 51
(test_no_pending_50, test_no_pending_51). The harness is never made green by weakening it: a later
plan may fix a harness bug, never drop a viewer, a token, a case or an exact-figure check.
"""

import datetime
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

import pytest

from backend import scope
from backend.main import app
from backend.tests.leak_fixture import VIEWERS, leak_world  # noqa: F401  (fixture)
from backend.tests.test_auth import _api_routes
from backend.tools import READ_TOOL_NAMES, TOOLS

# ---------------------------------------------------------------------------
# Classification (D-02)
# ---------------------------------------------------------------------------

# Scoped reads: (METHOD, path) -> the case ids that prove it.
SCOPED_READ: dict = {
    ("GET", "/accounts"): ("route-GET-accounts",),
    ("GET", "/platforms"): ("route-GET-platforms",),
    ("GET", "/platforms/{platform_id}/detail"): ("id-platform-detail",),
    ("GET", "/portfolio-events"): ("id-portfolio-events",),
    ("GET", "/closed-positions"): ("route-GET-closed-positions",),
    ("GET", "/investments/summary"): ("route-GET-investments-summary", "test_manual_price_is_per_owner"),
    ("GET", "/investments/history"): ("route-GET-investments-history",),
    ("GET", "/transactions"): ("route-GET-transactions", "id-transactions-account"),
    ("GET", "/cashflow/summary"): ("route-GET-cashflow-summary",),
    ("GET", "/net-worth"): ("route-GET-net-worth",),
    ("GET", "/cashflow/networth-history"): ("route-GET-cashflow-networth-history",),
    ("GET", "/categories"): ("route-GET-categories",),
    ("GET", "/threads"): ("route-GET-threads",),
    ("GET", "/threads/{thread_id}"): ("id-thread-detail",),
    ("GET", "/threads/{thread_id}/stream"): ("id-thread-stream",),
    ("GET", "/proposals"): ("route-GET-proposals",),
    ("GET", "/proposals/counts"): ("route-GET-proposals-counts",),
    ("GET", "/accounts/{account_id}/members"): ("test_members_list",),
    ("GET", "/accounts/{account_id}/members/preview"): (
        "test_preview", "test_preview_zero_and_negative", "test_preview_usd_rate"),
}

# Scoped writes: (METHOD, path) -> the case ids of test_write_leak_harness.py that prove it.
SCOPED_WRITE: dict = {
    ("POST", "/import"): ("imp-shared-name", "imp-shared-name-case", "imp-two-shared-names", "imp-hidden-name", "imp-own"),
    ("POST", "/threads/{thread_id}/attachments"): ("cr02-thread", "cr02-account", "cr02-upload-recheck"),
    ("PATCH", "/threads/{thread_id}"): ("thread-patch-foreign",),
    ("DELETE", "/threads/{thread_id}"): ("thread-delete-foreign",),
    ("POST", "/threads/{thread_id}/compact"): ("thread-compact-foreign",),
    ("POST", "/threads/{thread_id}/clear"): ("thread-clear-foreign",),
    ("POST", "/query-stream"): ("id-query-stream", "chat-cap-503", "chat-non-admin-no-ext"),
    ("POST", "/query-stream/{run_id}/cancel"): ("chat-cancel-foreign",),
    ("POST", "/accounts"): ("acct-create-hidden-name", "acct-create-visible-name-ci"),
    ("POST", "/accounts/{account_id}/members"): (
        "test_share_then_member_sees_it", "test_share_owner_only", "test_share_refusals", "test_share_twice"),
    ("DELETE", "/accounts/{account_id}/members/{user_id}"): (
        "test_unshare_and_leave", "test_leave_keeps_records", "test_trade_lock", "test_coupon_guard"),
    ("PUT", "/accounts/{account_id}"): (
        "acct-put-foreign", "acct-member-rename", "acct-member-currency", "acct-type-change-shared"),
    ("DELETE", "/accounts/{account_id}"): (
        "acct-delete-foreign", "acct-delete-reassign-foreign-target", "acct-member-delete",
        "acct-owner-delete-shared"),
    ("POST", "/accounts/{account_id}/adjust-balance"): ("acct-adjust-foreign", "member-adjust-balance"),
    ("POST", "/transactions"): ("name-tx-hidden", "name-tx-ambiguous"),
    ("POST", "/transactions/transfer"): ("name-transfer-hidden", "member-pair-both-writable"),
    ("PUT", "/transactions/{tx_id}"): (
        "tx-put-foreign", "tx-edit-trade-leg", "member-edit-record", "member-last-write-wins",
        "member-trade-owner-edit"),
    ("DELETE", "/transactions/{tx_id}"): (
        "tx-delete-foreign", "tx-delete-hidden-pair", "tx-delete-trade-leg", "member-delete-record",
        "member-delete-record-c", "member-delete-twice", "member-pair-both-writable"),
    ("POST", "/transactions/bulk-delete"): ("tx-bulk-delete-foreign", "tx-bulk-delete-trade-leg"),
    ("POST", "/transactions/bulk-recategorize"): ("tx-bulk-recat-foreign", "tx-bulk-recat-coupon-leg"),
    ("POST", "/platforms"): ("inv-platform-create",),
    ("PUT", "/platforms/{platform_id}"): ("inv-platform-put-foreign",),
    ("DELETE", "/platforms/{platform_id}"): ("inv-platform-delete-foreign", "inv-platform-reassign-foreign-target"),
    ("PUT", "/closed-positions/{closed_id}"): ("inv-closed-put-foreign",),
    ("DELETE", "/closed-positions/{closed_id}"): ("inv-closed-delete-foreign",),
    ("POST", "/prices/override"): ("inv-price-override",),
    ("POST", "/holdings"): ("inv-holding-post-foreign-platform", "inv-holding-coupon-foreign-account",
                            "member-coupon-account-shared"),
    ("PUT", "/holdings/{holding_id}"): ("inv-holding-put-foreign",),
    ("DELETE", "/holdings/{holding_id}"): ("inv-holding-delete-foreign",),
    ("POST", "/portfolio-events"): ("inv-event-post-foreign-platform",),
    ("PUT", "/portfolio-events/{event_id}"): ("inv-event-put-foreign", "inv-event-edit-after-leave"),
    ("DELETE", "/portfolio-events/{event_id}"): ("inv-event-delete-foreign", "inv-event-edit-after-leave"),
    ("POST", "/portfolio-events/funded-buy"): ("inv-funded-buy-foreign-platform", "member-funded-buy-shared"),
    ("POST", "/portfolio-events/funded-sell"): ("inv-funded-sell-foreign-platform", "member-funded-sell-shared"),
    ("PATCH", "/proposals/{proposal_id}/rows/{index}"): (
        "prop-skip-row-foreign", "aud-skip-row-member", "aud-session-required"),
    ("POST", "/proposals/{proposal_id}/confirm"): ("prop-confirm-foreign",),
    ("POST", "/proposals/{proposal_id}/approve"): (
        "prop-approve-foreign", "aud-first-wins", "aud-lock-recheck", "aud-apply-lost-access",
        "aud-session-required", "aud-outside-404"),
    ("POST", "/proposals/{proposal_id}/reject"): (
        "prop-reject-foreign", "aud-first-wins-reject", "aud-session-required"),
}

GLOBAL: dict = {
    ("GET", "/health"): "liveness, no data",
    ("GET", "/fx/rate"): "shared FX cache (D-20)",
    ("GET", "/settings"): "open to every user; llm_model and price_data_source are null for non-admins (D-18)",
    ("GET", "/attachments/locality"): "app setting",
    ("POST", "/prices/refresh"): "system fetch of market prices; writes no user-owned row",
    ("GET", "/users/directory"): "usernames of active users only, no financial data (D-10)",
    ("POST", "/categories"): "any user can add a category (D-19)",
}

# Admin-only routes (Phase 50 D-16, D-17): B, a non-admin, gets 403 "Admin only" on each.
_EXT_MCP = "D-17: external MCP is the admin's alone"
ADMIN_ONLY: dict = {
    ("GET", "/mcp-servers"): _EXT_MCP,
    ("POST", "/mcp-servers"): _EXT_MCP,
    ("PUT", "/mcp-servers/{server_id}"): _EXT_MCP,
    ("DELETE", "/mcp-servers/{server_id}"): _EXT_MCP,
    ("POST", "/mcp-servers/{server_id}/test"): _EXT_MCP,
    ("PUT", "/mcp-servers/{server_id}/enabled"): _EXT_MCP,
    ("PUT", "/mcp-servers/{server_id}/tools/{tool}"): _EXT_MCP,
    ("PUT", "/threads/{thread_id}/mcp-servers"): _EXT_MCP,
    ("POST", "/threads/{thread_id}/ext-calls/{call_id}"): _EXT_MCP,
    ("PUT", "/skills/{name}"): "D-16: an enabled skill injects text into every user's prompt",
    ("GET", "/skills"): "D-26: the skills list is the admin's alone (SET-01)",
    ("GET", "/skills/{name}"): "D-26: the skills list is the admin's alone (SET-01)",
    ("PUT", "/settings"): "D-18: server settings are the admin's alone (SET-01)",
    ("GET", "/settings/ollama-models"): "D-18: server settings are the admin's alone (SET-01)",
    **{k: "D-19: category rename, merge, edit and delete are the admin's alone (SET-01)" for k in (
        ("PUT", "/categories/{category_id}"), ("DELETE", "/categories/{category_id}"),
        ("POST", "/categories/merge"), ("POST", "/categories/rename"),
        ("GET", "/categories/{name}/affected-count"))},
    **{k: "D-10..D-16: the admin console" for k in (
        ("GET", "/admin/users"), ("GET", "/admin/invites"), ("POST", "/admin/invites"),
        ("DELETE", "/admin/invites/{invite_id}"), ("POST", "/admin/users/{user_id}/reset-link"),
        ("POST", "/admin/users/{user_id}/deactivate"), ("POST", "/admin/users/{user_id}/reactivate"),
        ("GET", "/admin/activity"))},
}

SELF: dict = {
    ("GET", "/auth/me"): "returns the caller's own principal",
    ("PUT", "/me/preferences"): "saves the caller's own preferences (D-17)",
    ("PUT", "/me/onboarding"): "saves the caller's own setup state (Phase 52 D-03)",
}

AUTH: dict = {
    ("POST", "/auth/login"): "signs a caller in",
    ("POST", "/auth/logout"): "ends the caller's session",
    ("PUT", "/auth/password"): "changes the caller's own password",
    ("POST", "/auth/reset/check"): "validates a reset link",
    ("POST", "/auth/reset"): "redeems a reset link",
    ("POST", "/auth/invite/check"): "validates an invite link",
    ("POST", "/auth/invite"): "redeems an invite link",
}


def _pending(phase: int, reason: str, *routes: str) -> dict:
    out = {}
    for r in routes:
        method, path = r.split(" ", 1)
        out[(method, path)] = (phase, reason)
    return out


# Empty at Phase 51 sign-off: every route is classified in its final class above.
PENDING: dict = {}

# The 17 read tools whose figures come from owned rows; list_categories is the one global read.
SCOPED_TOOLS = frozenset({
    "spending_total", "income_total", "net_total", "spending_by_category", "spending_in_category",
    "spending_before_after_purchase", "transaction_count", "largest_transactions",
    "average_daily_spending", "find_transactions", "find_platforms", "find_accounts",
    "monthly_trend", "account_balances", "net_worth", "recurring_charges", "compare_periods",
})
GLOBAL_TOOLS = frozenset({"list_categories"})
SCOPED_WRITE_TOOLS: dict = {  # tool -> case ids of test_write_leak_harness.py; filled as Phase 49 turns them green
    "propose_add_account": ("tool-propose_add_account",),
    "propose_edit_account": ("tool-propose_edit_account",),
    "propose_delete_account": ("tool-propose_delete_account",),
    "propose_add_balance_adjustment": ("tool-propose_add_balance_adjustment",),
    "propose_edit_transaction": ("tool-propose_edit_transaction",),
    "propose_delete_transaction": ("tool-propose_delete_transaction",),
    "propose_add_transaction": ("tool-propose_add_transaction",),
    "propose_add_transfer": ("tool-propose_add_transfer",),
    "propose_add_holding": ("tool-propose_add_holding",),
    "propose_edit_holding": ("tool-propose_edit_holding",),
    "propose_delete_holding": ("tool-propose_delete_holding",),
    "propose_add_funded_buy": ("tool-propose_add_funded_buy", "wr04-funded-tool"),
    "propose_add_funded_sell": ("tool-propose_add_funded_sell",),
}
PENDING_TOOLS: dict = {}
# Write tools only the admin may use: refused at propose time and re-checked at confirm (D-20 as amended).
_ADMIN_TOOL = "D-20: category rename and merge are the admin's alone; refused at propose time and re-checked at confirm"
ADMIN_TOOLS: dict = {"propose_rename_category": _ADMIN_TOOL, "propose_merge_category": _ADMIN_TOOL}


def _route_keys() -> set:
    return {
        (m, r.path)
        for r, _ in _api_routes(app.routes)
        for m in r.methods
        if m not in ("HEAD", "OPTIONS")
    }


def test_every_route_is_classified():
    from backend.tests.test_inbox_harness import INBOX_CASE_IDS  # lazy: that module imports this one
    from backend.tests.test_sharing import SHARING_CASE_IDS
    from backend.tests.test_write_leak_harness import WRITE_CASE_IDS  # lazy: that module imports this one

    classes = {"SCOPED_READ": SCOPED_READ, "SCOPED_WRITE": SCOPED_WRITE, "GLOBAL": GLOBAL, "SELF": SELF,
               "AUTH": AUTH, "ADMIN_ONLY": ADMIN_ONLY, "PENDING": PENDING}
    seen = _route_keys()
    unclassified = sorted(seen - set().union(*classes.values()))
    assert not unclassified, (
        f"classify these routes (SCOPED_READ, SCOPED_WRITE, GLOBAL, SELF, AUTH, ADMIN_ONLY or PENDING): {unclassified}")
    doubled = sorted(
        k for k in seen if sum(k in c for c in classes.values()) > 1
    )
    assert not doubled, f"each route belongs to exactly one class: {doubled}"
    for key, (phase, reason) in PENDING.items():
        assert phase in (49, 50, 51) and reason, f"PENDING {key} needs a phase and a reason"
    known = ({c.id for c in CASES} | {c.id for c in ID_CASES} | {"test_manual_price_is_per_owner"}
             | set(SHARING_CASE_IDS) | set(INBOX_CASE_IDS))
    missing = sorted(i for ids in SCOPED_READ.values() for i in ids if i not in known)
    assert not missing, f"scoped reads without a case: {missing}"
    unproven = sorted(i for ids in (*SCOPED_WRITE.values(), *SCOPED_WRITE_TOOLS.values()) for i in ids
                      if i not in WRITE_CASE_IDS and i not in SHARING_CASE_IDS and i not in INBOX_CASE_IDS
                      and i not in {c.id for c in ID_CASES})
    assert not unproven, f"scoped writes without a case in test_write_leak_harness.WRITE_CASE_IDS: {unproven}"
    assert {c.id for c in CASES if c.id.startswith("tool-")} == {f"tool-{n}" for n in SCOPED_TOOLS}, (
        "every scoped tool needs a tool-<name> case")


def test_every_tool_is_classified():
    assert not SCOPED_TOOLS & GLOBAL_TOOLS, "a read tool is scoped or global, not both"
    assert SCOPED_TOOLS | GLOBAL_TOOLS == READ_TOOL_NAMES, (
        f"unclassified read tools: {sorted(READ_TOOL_NAMES - SCOPED_TOOLS - GLOBAL_TOOLS)}; "
        f"stale: {sorted((SCOPED_TOOLS | GLOBAL_TOOLS) - READ_TOOL_NAMES)}"
    )
    pools = (set(PENDING_TOOLS), set(SCOPED_WRITE_TOOLS), set(ADMIN_TOOLS))
    assert sum(map(len, pools)) == len(set().union(*pools)), "a write tool is in one class only (pending, scoped or admin)"
    classified = set().union(*pools)
    assert set(TOOLS) - READ_TOOL_NAMES == classified, (
        f"write tools in none of PENDING_TOOLS, SCOPED_WRITE_TOOLS, ADMIN_TOOLS: {sorted(set(TOOLS) - READ_TOOL_NAMES - classified)}; "
        f"stale: {sorted(classified - (set(TOOLS) - READ_TOOL_NAMES))}"
    )


def test_pending_entries_are_live():
    seen = _route_keys()
    for label, entries in (("SCOPED_READ", SCOPED_READ), ("SCOPED_WRITE", SCOPED_WRITE), ("GLOBAL", GLOBAL),
                           ("SELF", SELF), ("AUTH", AUTH), ("ADMIN_ONLY", ADMIN_ONLY), ("PENDING", PENDING)):
        stale = sorted(set(entries) - seen)
        assert not stale, f"{label} names routes that no longer exist: {stale}"
    for label, names in (("SCOPED_TOOLS", SCOPED_TOOLS), ("GLOBAL_TOOLS", GLOBAL_TOOLS),
                         ("PENDING_TOOLS", set(PENDING_TOOLS)), ("SCOPED_WRITE_TOOLS", set(SCOPED_WRITE_TOOLS)),
                         ("ADMIN_TOOLS", set(ADMIN_TOOLS))):
        stale = sorted(set(names) - set(TOOLS))
        assert not stale, f"{label} names tools that no longer exist: {stale}"


def test_no_pending_50():
    """Phase 50 is done when nothing is left in its bucket (D-01): 51 entries may remain."""
    left = sorted([f"{m} {p}" for (m, p), (phase, _) in PENDING.items() if phase == 50]
                  + [t for t, (phase, _) in PENDING_TOOLS.items() if phase == 50])
    assert not left, f"entries still tagged 50: {left}"


def test_no_pending_51():
    """Phase 51 is done when nothing is left in its bucket (D-01)."""
    left = sorted([f"{m} {p}" for (m, p), (phase, _) in PENDING.items() if phase == 51]
                  + [t for t, (phase, _) in PENDING_TOOLS.items() if phase == 51])
    assert not left, f"entries still tagged 51: {left}"


def _admin_only_call(w, key: tuple) -> tuple:
    """(method, url, json body) for one ADMIN_ONLY route, with ids that can't exist and valid minimal bodies."""
    method, path = key
    ghost = f"zz51-{w.hex}"
    ids = {"{server_id}": str(uuid.uuid4()), "{call_id}": str(uuid.uuid4()), "{tool}": "zz51tool",
           "{thread_id}": str(w.thread["B"][0]), "{name}": ghost, "{category_id}": "2000000000",
           "{invite_id}": "2000000000", "{user_id}": str(w.uid["C"])}
    url = path
    for k, v in ids.items():
        url = url.replace(k, v)
    body = {
        ("POST", "/mcp-servers"): {"slug": ghost, "transport": "http", "url": "http://127.0.0.1:9/zz51"},
        ("PUT", "/mcp-servers/{server_id}"): {"url": "http://127.0.0.1:9/zz51"},
        ("PUT", "/mcp-servers/{server_id}/enabled"): {"enabled": False},
        ("PUT", "/mcp-servers/{server_id}/tools/{tool}"): {"policy": "ask"},
        ("PUT", "/threads/{thread_id}/mcp-servers"): {"server_ids": []},
        ("POST", "/threads/{thread_id}/ext-calls/{call_id}"): {"approve": True},
        ("PUT", "/skills/{name}"): {"enabled": False},
        ("PUT", "/settings"): {},
        ("PUT", "/categories/{category_id}"): {},
        ("POST", "/categories/rename"): {"old_name": ghost, "new_name": ghost + "b"},
        ("POST", "/categories/merge"): {"from_name": ghost, "into_name": ghost + "b"},
    }.get(key)
    return method, url, body


def snapshot() -> tuple:
    """What a refused admin call must leave alone: external MCP, users and their tokens and
    sessions, categories, the app settings rows and the audit trail's high-water mark."""
    from sqlalchemy import text

    from backend.db import engine

    counts = ("mcp_servers", "thread_mcp_servers", "users", "user_tokens", "sessions", "categories")
    with engine.connect() as c:
        return (
            tuple(c.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in counts),
            c.execute(text("SELECT COUNT(*) FROM users WHERE is_active")).scalar_one(),
            tuple(tuple(r) for r in c.execute(text("SELECT key, value::text FROM app_settings ORDER BY key"))),
            c.execute(text("SELECT COALESCE(MAX(id), 0) FROM audit_log")).scalar_one(),
        )


@pytest.mark.parametrize("key", sorted(ADMIN_ONLY), ids=[f"{m} {p}" for m, p in sorted(ADMIN_ONLY)])
def test_admin_only_refuses_non_admin(authed, leak_world, key):
    """B, a non-admin, gets 403 'Admin only' and nothing changes; the admin's own call is let through.

    Found while writing this: main.py's /mcp guard matches request.url.path.startswith("/mcp"), so
    every /mcp-servers* call with a session header is answered 401 before its route runs. The plan
    that makes these routes admin-only has to narrow that match to /mcp and /mcp/ first."""
    from sqlalchemy import text

    from backend import users
    from backend.db import engine

    w = leak_world
    method, url, body = _admin_only_call(w, key)

    before = snapshot()
    try:
        r = authed.request(method, url, headers=w.headers["B"], **({"json": body} if body is not None else {}))
        assert (r.status_code, r.json()) == (403, {"detail": "Admin only"}), (
            f"B on {method} {key[1]}: {r.status_code} {r.text[:120]}")
        assert snapshot() == before, "a refused call changed the MCP tables, users, categories, settings or audit trail"
        if key == ("GET", "/mcp-servers"):
            raw, _ = users.create_session(users.admin_user_id(), False)
            try:
                assert authed.get(url, headers={"X-Monai-Session": raw}).status_code == 200
            finally:
                with engine.begin() as c:
                    c.execute(text("DELETE FROM sessions WHERE token_hash = :h"), {"h": users.token_hash(raw)})
    finally:  # while red these calls really run
        with engine.begin() as c:
            c.execute(text("DELETE FROM mcp_servers WHERE slug = :s"), {"s": f"zz51-{w.hex}"})
            c.execute(text("UPDATE users SET is_active = true WHERE id = :u"), {"u": w.uid["C"]})


@pytest.mark.parametrize("key", sorted(ADMIN_ONLY), ids=[f"{m} {p}" for m, p in sorted(ADMIN_ONLY)])
def test_admin_only_refuses_anonymous(authed, leak_world, key):
    """No proxy key, or the key with a session that does not exist: 401, and nothing changes."""
    method, url, body = _admin_only_call(leak_world, key)
    before = snapshot()
    for how, headers in (("no key", {"MONAI_API_KEY": ""}), ("bogus session", {"X-Monai-Session": "zz51-not-a-session"})):
        r = authed.request(method, url, headers=headers, **({"json": body} if body is not None else {}))
        assert r.status_code == 401, f"{how} on {method} {key[1]}: {r.status_code} {r.text[:120]}"
    assert snapshot() == before, "a refused anonymous call changed something"


def test_settings_masked_for_non_admin(authed, leak_world):
    """GET /settings is open to every user, but llm_model and price_data_source are JSON null for B (D-18)."""
    from sqlalchemy import text

    from backend import users
    from backend.db import engine

    r = authed.get("/settings", headers=leak_world.headers["B"])
    assert r.status_code == 200, r.text[:120]
    body = r.json()
    assert set(body) == {"llm_model", "base_currency", "price_data_source"}
    assert body["llm_model"] is None and body["price_data_source"] is None
    assert isinstance(body["base_currency"], str)

    raw, _ = users.create_session(users.admin_user_id(), False)
    try:
        full = authed.get("/settings", headers={"X-Monai-Session": raw}).json()
        assert set(full) == {"llm_model", "base_currency", "price_data_source"}
        assert all(isinstance(v, str) for v in full.values()), full
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM sessions WHERE token_hash = :h"), {"h": users.token_hash(raw)})


_ADMIN_TOOL_REFUSAL = {
    "propose_rename_category": "Only the admin can rename categories",
    "propose_merge_category": "Only the admin can merge categories",
}


@pytest.mark.parametrize("tool", sorted(ADMIN_TOOLS))
def test_admin_tools_refuse_non_admin(leak_world, tool):
    """B gets the exact refusal from the propose tool (no proposal row) and from the apply (nothing changes)."""
    from sqlalchemy import text

    from backend import writes
    from backend.db import SessionLocal, engine

    w = leak_world
    msg = _ADMIN_TOOL_REFUSAL[tool]
    ghost = f"zz51-{w.hex}"
    kw = ({"old_name": w.category, "new_name": ghost} if tool == "propose_rename_category"
          else {"from_name": w.category, "into_name": ghost})
    apply = writes.apply_rename_category if tool == "propose_rename_category" else writes.apply_merge_category

    def proposals() -> set:
        with engine.connect() as c:
            return set(c.execute(text("SELECT id FROM proposals WHERE created_by_user_id = :u"),
                                 {"u": w.uid["B"]}).scalars())

    def category_rows() -> list:
        with engine.connect() as c:
            return list(c.execute(text("SELECT id, name FROM categories WHERE name IN (:a, :b) ORDER BY id"),
                                  {"a": w.category, "b": ghost}))

    rows, before = category_rows(), proposals()
    try:
        assert call_tool(w, "B", tool, **kw) == {"tool": tool, "error": msg}
        assert proposals() == before, "a refused propose added a proposal row"
        with as_viewer(w, "B"), SessionLocal() as db:
            try:
                with pytest.raises(ValueError, match=msg):
                    apply(db, *kw.values())
            finally:  # while red the apply really runs inside this transaction
                db.rollback()
        assert category_rows() == rows, "a refused apply changed a category"
    finally:  # while red the propose really adds a row, and later cases count B's proposals
        extra = proposals() - before
        if extra:
            with engine.begin() as c:
                c.execute(text("DELETE FROM proposals WHERE id = ANY(:i)"), {"i": list(extra)})


def test_any_user_can_add_category(authed, leak_world):
    """Adding a category is open to every user (D-19)."""
    from sqlalchemy import text

    from backend.db import engine

    name = f"zz51-{leak_world.hex}-add"
    try:
        r = authed.post("/categories", headers=leak_world.headers["B"], json={"name": name, "kind": "expense", "color": "#112233"})
        assert r.status_code == 201, r.text[:120]
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM categories WHERE name = :n"), {"n": name})


def test_admin_only_routes_require_admin():
    """auth.require_admin is reachable in each ADMIN_ONLY route's dependency tree."""
    import backend.auth as auth
    from backend.tests.test_auth import _calls

    missing = []
    for r, inherited in _api_routes(app.routes):
        for m in r.methods:
            if (m, r.path) in ADMIN_ONLY:
                reached = set(_calls(r.dependant)) | {d.dependency for d in inherited}
                if auth.require_admin not in reached:
                    missing.append(f"{m} {r.path}")
    assert not missing, f"admin-only routes that never call require_admin: {sorted(missing)}"


# ---------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def _no_price_refresh():
    """GET /investments/summary and the platform detail call prices.refresh_all_prices, a system
    job (D-11a) that would reach the network adapters; the harness replaces it for the module."""
    import backend.prices as prices

    from backend import fx

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(prices, "refresh_all_prices", lambda *a, **k: {"refreshed": 0, "skipped": 0, "failed": 0})
        mp.setitem(fx.FX_ADAPTERS, "frankfurter", lambda base, quote, as_of: None)  # no network
        mp.setitem(fx.FX_RANGE_ADAPTERS, "frankfurter", lambda base, quote, start, end: None)
        yield


def blob(body) -> str:
    return json.dumps(body, default=str)


def get(authed, world, v: str, path: str, **params):
    """GET as viewer v (46-era session header plus the proxy key)."""
    return authed.get(path, params=params or None, headers=world.headers[v])


def as_viewer(world, v: str):
    """Context manager running a tool as viewer v (CURRENT_USER_ID is a 46-era name)."""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        token = scope.CURRENT_USER_ID.set(world.uid[v])
        try:
            yield
        finally:
            scope.CURRENT_USER_ID.reset(token)

    return _cm()


def call_tool(world, v: str, tool: str, /, **kw):
    with as_viewer(world, v):
        return TOOLS[tool](**kw)


def assert_no_foreign(world, v: str, body, *, numbers: bool = False) -> None:
    """Fail when a token (or, for row listings, an amount) private to another user appears."""
    from backend.tests.leak_fixture import has_number

    text_ = blob(body)
    leaked = sorted(t for t in world.hidden_tokens(v) if t in text_)
    assert not leaked, f"viewer {v} sees tokens that are not theirs: {leaked}"
    if numbers:
        leaked_n = sorted(n for n in world.hidden_numbers(v) if has_number(text_, n))
        assert not leaked_n, f"viewer {v} sees amounts that are not theirs: {leaked_n}"


@dataclass
class Case:
    id: str
    run: Callable  # (authed, world, v) -> body
    check: Callable  # (world, v, body) -> None


def _ok(r):
    assert r.status_code == 200, f"{r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:200]}"
    return r.json()




# ---------------------------------------------------------------------------
# Expected figures, derived from the seeded rows with the tools' own conventions
# (expenses positive, transfers excluded, windows half-open on the date)
# ---------------------------------------------------------------------------

MISSING_INT = 2_000_000_000


def _dec(x) -> Decimal:
    return Decimal(str(x))


def _day(t) -> datetime.date:
    return t.date.date()


def _within(t, start, end_excl) -> bool:
    return (start is None or _day(t) >= start) and (end_excl is None or _day(t) < end_excl)


def spend(txs, start=None, end_excl=None) -> Decimal:
    return sum((-t.amount for t in txs if t.amount < 0 and _within(t, start, end_excl)), Decimal(0))


def income(txs, start=None, end_excl=None) -> Decimal:
    return sum((t.amount for t in txs if t.amount > 0 and _within(t, start, end_excl)), Decimal(0))


def liquid_total(w, v) -> Decimal:
    return sum((w.balance(a.key) for a in w.visible_accts(v)), Decimal(0))


def invest_total(w, v) -> Decimal:
    return sum((h.quantity * h.price for h in w.holds_of(v)), Decimal(0))


def realized_total(w, v) -> Decimal:
    return w.closed[v][1] if v in w.closed else Decimal(0)


def win(w) -> dict:
    return {"period": "custom", "start_date": "1995-01-01", "end_date": w.today.isoformat()}


def _ids(rows) -> list:
    return sorted(r["id"] for r in rows)


def _no_error(v, body) -> None:
    assert "error" not in body, f"viewer {v}: tool refused: {body.get('error')}"


def _trend_rows_ok(w, v, rows) -> None:
    """Each month's income, expense and net equal the viewer's own rows of that month."""
    txs = w.visible_tx(v)
    for r in rows:
        y, m = map(int, r["month"].split("-"))
        start = datetime.date(y, m, 1)
        end = datetime.date(y + (m == 12), m % 12 + 1, 1)
        assert (r["income"], r["expense"]) == (float(income(txs, start, end)), float(spend(txs, start, end))), (
            f"viewer {v}: month {r['month']} figures are not the viewer's own")
        assert r["net"] == float(income(txs, start, end) - spend(txs, start, end))


def _history_by_account(w, v) -> dict:
    """The trend's liquid by_account for v: display names, ' (<id>)' on the later of two equal names."""
    out, seen = {}, set()
    for a in sorted(w.visible_accts(v), key=lambda a: a.id):
        key = f"{a.name} ({a.id})" if a.name in seen else a.name
        seen.add(a.name)
        extra = w.correction[v][1] if v in w.correction and a.key == f"{v}_priv" else Decimal(0)
        out[key] = w.balance(a.key) + extra
    return out


def _own_ticker(w, v) -> str:
    return w.event[v][2] if v in w.event else w.event["A"][2]


# ---------------------------------------------------------------------------
# Scoped reads: routes
# ---------------------------------------------------------------------------


def _accounts_run(authed, w, v):
    return _ok(get(authed, w, v, "/accounts"))


def _accounts_check(w, v, body):
    ids = [a["id"] for a in body]
    assert sorted(ids) == w.visible_account_ids(v), (
        f"viewer {v}: account ids {sorted(ids)} != visible {w.visible_account_ids(v)}"
    )
    assert_no_foreign(w, v, body)


def _platforms_check(w, v, body):
    assert _ids(body) == sorted(w.owned_platform_ids(v)), f"viewer {v}: platforms {_ids(body)}"
    assert_no_foreign(w, v, body)


def _closed_check(w, v, body):
    own = [w.closed[v][0]] if v in w.closed else []
    assert _ids(body) == own, f"viewer {v}: closed positions {_ids(body)} != {own}"
    for r in body:
        assert _dec(r["realized_pnl"]) == w.closed[v][1]
    assert_no_foreign(w, v, body, numbers=True)


def _summary_check(w, v, body):
    assert sorted(g["platform_id"] for g in body["groups"]) == sorted(w.owned_platform_ids(v)), (
        f"viewer {v}: platform groups are not the viewer's own")
    tickers = sorted(h["ticker"] for g in body["groups"] for h in g["holdings"])
    assert tickers == sorted(h.ticker for h in w.holds_of(v)), f"viewer {v}: holdings {tickers}"
    assert _dec(body["total_value"]) == invest_total(w, v), f"viewer {v}: investment total"
    assert _dec(body["total_realized_pnl"]) == realized_total(w, v), f"viewer {v}: realized P&L"
    assert_no_foreign(w, v, body)


def _history_check(w, v, body):
    pts = body["points"]
    if v in w.history:
        day, mv, cb, _t = w.history[v]
        assert [(p["date"], _dec(p["total_market_value"]), _dec(p["total_pnl"])) for p in pts] == [
            (day.isoformat(), mv, mv - cb)], f"viewer {v}: value history is not the viewer's own"
    else:
        assert pts == [], f"viewer {v}: value history should be empty"
    assert_no_foreign(w, v, body)


def _transactions_run(authed, w, v):
    return _ok(get(authed, w, v, "/transactions", **({"q": w.hex, "limit": 500} if v != "D" else {})))


def _transactions_check(w, v, body):
    assert _ids(body) == sorted(t.id for t in w.visible_tx(v)), f"viewer {v}: transaction ids"
    assert_no_foreign(w, v, body, numbers=True)


def _cashflow_run(authed, w, v):
    return _ok(get(authed, w, v, "/cashflow/summary", **win(w)))


def _cashflow_check(w, v, body):
    txs = w.visible_tx(v)
    assert body["totals"] == {"income": float(income(txs)), "expense": float(spend(txs)),
                              "net": float(income(txs) - spend(txs))}, f"viewer {v}: totals"
    assert _ids(body["accounts"]) == w.visible_account_ids(v), f"viewer {v}: accounts"
    bal = {a.id: float(w.balance(a.key)) for a in w.visible_accts(v)}
    assert {r["id"]: r["current_balance"] for r in body["accounts"]} == bal, f"viewer {v}: balances"
    assert [(c["name"], c["total"]) for c in body["by_category"]] == (
        [(w.category, float(spend(txs)))] if spend(txs) else []), f"viewer {v}: category rollup"
    _trend_rows_ok(w, v, body["trend"])
    assert_no_foreign(w, v, body)


def _networth_check(w, v, body):
    assert _dec(body["liquid_total"]) == liquid_total(w, v), f"viewer {v}: liquid total"
    assert _dec(body["investment_total"]) == invest_total(w, v), f"viewer {v}: investment total"
    assert _dec(body["total"]) == liquid_total(w, v) + invest_total(w, v), f"viewer {v}: total"
    assert (body["accounts_covered"], body["accounts_total"]) == (len(w.visible_accts(v)),) * 2
    assert _ids(body["liquid_accounts"]) == w.visible_account_ids(v), f"viewer {v}: liquid accounts"
    assert_no_foreign(w, v, body)


def _history_run(authed, w, v):
    return _ok(get(authed, w, v, "/investments/history", range="All"))


def _trend_run(authed, w, v):
    return _ok(get(authed, w, v, "/cashflow/networth-history", months=72))


def _trend_check(w, v, body):
    last = body["rows"][-1]
    liquid, invest = last["liquid"], last["investment"]
    want = _history_by_account(w, v)
    if want:
        got = {k: _dec(x) for k, x in (liquid["by_account"] or {}).items()}
        assert got == want, f"viewer {v}: liquid series {sorted(got)} != {sorted(want)}"
        assert _dec(liquid["total"]) == sum(want.values(), Decimal(0))
    else:
        assert not liquid["by_account"], f"viewer {v}: liquid series should be empty"
    if v in w.history:
        key = f"{w.history[v][3]}@{w.platform_id[v]}"
        assert {k: _dec(x) for k, x in (invest["by_position"] or {}).items()} == {key: w.history[v][1]}, (
            f"viewer {v}: investment series is not the viewer's own position")
        assert _dec(invest["total"]) == w.history[v][1]
    else:
        assert not invest["by_position"], f"viewer {v}: investment series should be empty"
    assert_no_foreign(w, v, body)


def _categories_check(w, v, body):
    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n["children"])

    node = next(n for n in walk(body) if n["name"] == w.category)
    assert node["tx_count"] == len(w.visible_tx(v)), f"viewer {v}: category count {node['tx_count']}"


def _threads_check(w, v, body):
    own = [str(w.thread[v][0])] if v in w.thread else []
    assert sorted(t["id"] for t in body) == own, f"viewer {v}: threads"
    assert_no_foreign(w, v, body)


def _proposals_check(w, v, body):
    own = [str(w.proposal[v][0])] if v in w.proposal else []
    assert sorted(str(p["id"]) for p in body) == own, f"viewer {v}: proposals"
    assert_no_foreign(w, v, body)


def _counts_check(w, v, body):
    assert body == {"pending": 1 if v in w.proposal else 0}, f"viewer {v}: pending count {body}"


def _route(case_id, path, check, **params):
    return Case(case_id, lambda authed, w, v: _ok(get(authed, w, v, path, **params)), check)


# ---------------------------------------------------------------------------
# Scoped reads: tools (17), arguments cover both 1995 and today
# ---------------------------------------------------------------------------


def _tool(name, args, check):
    def run(authed, w, v):
        return call_tool(w, v, name, **args(w, v))

    def checked(w, v, body):
        _no_error(v, body)
        check(w, v, body)

    return Case(f"tool-{name}", run, checked)


def _t_total(key, fn):
    def check(w, v, body):
        want = float(fn(w.visible_tx(v)))
        assert body[key] == want, f"viewer {v}: {key} {body[key]} != {want}"
        assert_no_foreign(w, v, body)

    return check


def _before_after_args(w, v):
    return {"ticker": _own_ticker(w, v), "category": w.category}


def _t_by_category(w, v, body):
    txs = w.visible_tx(v)
    assert [tuple(r) for r in body["rows"]] == ([(w.category, float(spend(txs)))] if spend(txs) else []), (
        f"viewer {v}: category rows")
    assert_no_foreign(w, v, body)


def _t_in_category(w, v, body):
    assert body["total"] == float(spend(w.visible_tx(v))), f"viewer {v}: spending in category"
    assert_no_foreign(w, v, body)


def _t_count(w, v, body):
    assert body["count"] == len(w.visible_tx(v)), f"viewer {v}: transaction count"


def _t_largest(w, v, body):
    want = sorted((t.merchant, float(-t.amount)) for t in w.visible_tx(v) if t.amount < 0)
    assert sorted((r["merchant"], r["amount"]) for r in body["rows"]) == want, f"viewer {v}: largest rows"
    assert_no_foreign(w, v, body, numbers=True)


def _t_average(w, v, body):
    days = (w.today - datetime.date(1995, 1, 1)).days + 1
    total = float(spend(w.visible_tx(v)))
    assert (body["total"], body["days"]) == (total, days), f"viewer {v}: average basis"
    assert body["average"] == pytest.approx(total / days)


def _t_find_tx(w, v, body):
    assert _ids(body["rows"]) == sorted(t.id for t in w.visible_tx(v)), f"viewer {v}: found transactions"
    assert_no_foreign(w, v, body, numbers=True)


def _t_find_platforms(w, v, body):
    assert _ids(body["rows"]) == sorted(w.owned_platform_ids(v)), f"viewer {v}: found platforms"
    assert_no_foreign(w, v, body)


def _t_find_accounts(w, v, body):
    assert _ids(body["rows"]) == w.visible_account_ids(v), f"viewer {v}: found accounts"
    assert_no_foreign(w, v, body)


def _t_monthly(w, v, body):
    _trend_rows_ok(w, v, body["rows"])
    seen = sum(r["expense"] for r in body["rows"])
    assert seen > 0 or v == "D", f"viewer {v}: the trend window holds none of the viewer's own rows"
    assert_no_foreign(w, v, body)


def _t_balances(w, v, body):
    assert _ids(body["rows"]) == w.visible_account_ids(v), f"viewer {v}: balance rows"
    got = {r["id"]: r["current_balance"] for r in body["rows"]}
    assert got == {a.id: float(w.balance(a.key)) for a in w.visible_accts(v)}, f"viewer {v}: balances"
    assert_no_foreign(w, v, body)


def _t_networth(w, v, body):
    _networth_check(w, v, body)
    assert body["total_realized_pnl"] == float(realized_total(w, v)), f"viewer {v}: realized P&L"


def _t_recurring(w, v, body):
    labels = [g["label"] for g in body["groups"]]
    if v in w.sub_merchant:
        assert labels == [w.sub_merchant[v]], f"viewer {v}: recurring groups {labels}"
        g = body["groups"][0]
        assert (g["occurrences"], g["typical_amount"], g["cadence"]) == (3, float(w.sub_amount[v]), "monthly")
    else:
        assert (labels, body["total_detected"]) == ([], 0), f"viewer {v}: recurring groups {labels}"
    assert_no_foreign(w, v, body)


def _compare_args(w, v):
    return {"period_a": "custom", "a_start_date": "1995-01-01", "a_end_date": "1995-12-31",
            "period_b": "custom", "b_start_date": (w.today - datetime.timedelta(days=70)).isoformat(),
            "b_end_date": w.today.isoformat()}


def _t_compare(w, v, body):
    txs = w.visible_tx(v)
    cur = w.today - datetime.timedelta(days=70)
    sp = body["totals"]["spending"]
    assert (sp["base"], sp["current"]) == (
        float(spend(txs, datetime.date(1995, 1, 1), datetime.date(1996, 1, 1))),
        float(spend(txs, cur, w.today + datetime.timedelta(days=1)))), f"viewer {v}: compared spending"
    assert body["totals"]["income"]["base"] == float(income(txs, datetime.date(1995, 1, 1), datetime.date(1996, 1, 1)))
    assert_no_foreign(w, v, body)


def _before_after_run(authed, w, v):
    return call_tool(w, v, "spending_before_after_purchase", **_before_after_args(w, v))


def _before_after_case_check(w, v, body):
    txs = w.visible_tx(v)
    if v not in w.event:
        # the error echoes the ticker the caller asked about, so no token scan here
        assert "error" in body and "before_total" not in body, f"viewer {v}: another user's purchase date was used"
        return
    pivot = w.event[v][1]
    n = (w.today - pivot).days
    end = w.today + datetime.timedelta(days=1)
    assert body["pivot_date"] == pivot.isoformat() and body["window_days"] == n
    assert body["before_total"] == float(spend(txs, pivot - datetime.timedelta(days=n), pivot))
    assert body["after_total"] == float(spend(txs, pivot, end)), f"viewer {v}: after-purchase spending"
    assert_no_foreign(w, v, body)


def _tool_cases() -> list:
    wn = lambda w, v: win(w)  # noqa: E731
    return [
        _tool("spending_total", wn, _t_total("total", spend)),
        _tool("income_total", wn, _t_total("total", income)),
        _tool("net_total", wn, _t_total("net", lambda txs: income(txs) - spend(txs))),
        _tool("spending_by_category", lambda w, v: {**win(w), "limit": 50}, _t_by_category),
        _tool("spending_in_category", lambda w, v: {"category": w.category, **win(w)}, _t_in_category),
        Case("tool-spending_before_after_purchase", _before_after_run, _before_after_case_check),
        _tool("transaction_count", lambda w, v: {**win(w), "kind": "all"}, _t_count),
        _tool("largest_transactions", lambda w, v: {**win(w), "limit": 50, "kind": "expense"}, _t_largest),
        _tool("average_daily_spending", wn, _t_average),
        _tool("find_transactions", lambda w, v: {**win(w), "limit": 50}, _t_find_tx),
        _tool("find_platforms", lambda w, v: {"name": w.hex, "limit": 50}, _t_find_platforms),
        _tool("find_accounts", lambda w, v: {"name": w.hex, "limit": 50}, _t_find_accounts),
        _tool("monthly_trend", lambda w, v: {"months": 6}, _t_monthly),
        _tool("account_balances", lambda w, v: {}, _t_balances),
        _tool("net_worth", lambda w, v: {}, _t_networth),
        _tool("recurring_charges", lambda w, v: {"months": 24, "limit": 50}, _t_recurring),
        _tool("compare_periods", _compare_args, _t_compare),
    ]


CASES: list = [
    Case("route-GET-accounts", _accounts_run, _accounts_check),
    _route("route-GET-platforms", "/platforms", _platforms_check),
    _route("route-GET-closed-positions", "/closed-positions", _closed_check),
    _route("route-GET-investments-summary", "/investments/summary", _summary_check),
    Case("route-GET-investments-history", _history_run, _history_check),
    Case("route-GET-transactions", _transactions_run, _transactions_check),
    Case("route-GET-cashflow-summary", _cashflow_run, _cashflow_check),
    _route("route-GET-net-worth", "/net-worth", _networth_check),
    Case("route-GET-cashflow-networth-history", _trend_run, _trend_check),
    _route("route-GET-categories", "/categories", _categories_check),
    _route("route-GET-threads", "/threads", _threads_check),
    _route("route-GET-proposals", "/proposals", _proposals_check),
    _route("route-GET-proposals-counts", "/proposals/counts", _counts_check),
    *_tool_cases(),
]


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_scoped_read(authed, leak_world, case):
    for v in VIEWERS:
        case.check(leak_world, v, case.run(authed, leak_world, v))


# ---------------------------------------------------------------------------
# Another user's id answers like an id that does not exist (D-03, D-17)
# ---------------------------------------------------------------------------


def _answer(resp, rid) -> tuple:
    body = resp.text.replace(str(rid), "<id>")
    return resp.status_code, body


def _parity(foreign, foreign_id, missing, missing_id) -> None:
    assert _answer(foreign, foreign_id) == _answer(missing, missing_id), (
        f"a foreign id must answer like a missing one: foreign {foreign.status_code} {foreign.text[:120]!r} "
        f"vs missing {missing.status_code} {missing.text[:120]!r}")


@dataclass
class IdCase:
    id: str
    run: Callable  # (authed, world, monkeypatch) -> None, asserts


def _platform_detail(authed, w, mp):
    own = get(authed, w, "A", f"/platforms/{w.platform_id['A']}/detail")
    assert own.status_code == 200 and own.json()["platform_id"] == w.platform_id["A"]
    f = get(authed, w, "A", f"/platforms/{w.platform_id['B']}/detail")
    m = get(authed, w, "A", f"/platforms/{MISSING_INT}/detail")
    _parity(f, w.platform_id["B"], m, MISSING_INT)


def _portfolio_events(authed, w, mp):
    own = get(authed, w, "A", "/portfolio-events", platform_id=w.platform_id["A"])
    assert own.status_code == 200 and [e["ticker"] for e in own.json()] == [w.event["A"][2]]
    f = get(authed, w, "A", "/portfolio-events", platform_id=w.platform_id["B"])
    m = get(authed, w, "A", "/portfolio-events", platform_id=MISSING_INT)
    _parity(f, w.platform_id["B"], m, MISSING_INT)


def _thread_detail(authed, w, mp):
    own = get(authed, w, "A", f"/threads/{w.thread['A'][0]}")
    assert own.status_code == 200 and own.json()["id"] == str(w.thread["A"][0])
    miss = uuid.uuid4()
    _parity(get(authed, w, "A", f"/threads/{w.thread['B'][0]}"), w.thread["B"][0],
            get(authed, w, "A", f"/threads/{miss}"), miss)


def _registries(w, mp):
    """Fresh run registries holding a finished run per thread (so a stream ends)."""
    import backend.query as q

    mp.setattr(q, "_ACTIVE", {})
    mp.setattr(q, "_LAST", {})
    for v in ("A", "B"):
        run = q.Run(key=str(w.thread[v][0]))
        q.push(run, q._sse({"type": "answer", "text": w.thread[v][2], "trace": [], "proposals": []}))
        q.push(run, q._DONE)
        run.done = True
        q._ACTIVE[run.key] = run
    return q


def _thread_stream(authed, w, mp):
    _registries(w, mp)
    own = get(authed, w, "A", f"/threads/{w.thread['A'][0]}/stream")
    assert own.status_code == 200 and w.thread["A"][2] in own.text
    miss = uuid.uuid4()
    _parity(get(authed, w, "A", f"/threads/{w.thread['B'][0]}/stream"), w.thread["B"][0],
            get(authed, w, "A", f"/threads/{miss}/stream"), miss)


def _query_stream(authed, w, mp):
    q = _registries(w, mp)
    q._ACTIVE[str(w.thread["B"][0])].done = False  # B's turn is running

    def post(tid):
        return authed.post("/query-stream", json={"question": "zz48 hello", "thread_id": str(tid)},
                           headers=w.headers["A"])

    miss = uuid.uuid4()
    _parity(post(w.thread["B"][0]), w.thread["B"][0], post(miss), miss)


def _transactions_account(authed, w, mp):
    own = get(authed, w, "A", "/transactions", account_id=w.accts["A_priv"].id)
    assert own.status_code == 200 and len(own.json()) == sum(t.acct == "A_priv" for t in w.txs)
    f = get(authed, w, "A", "/transactions", account_id=w.accts["B_priv"].id)
    m = get(authed, w, "A", "/transactions", account_id=MISSING_INT)
    _parity(f, w.accts["B_priv"].id, m, MISSING_INT)


def _tool_ticker(authed, w, mp):
    own = call_tool(w, "B", "spending_before_after_purchase", ticker=w.event["B"][2], category=w.category)
    assert "error" not in own and own["pivot_date"] == w.event["B"][1].isoformat()
    ghost = f"ZZ48NOWHERE{w.hex.upper()}"
    f = call_tool(w, "B", "spending_before_after_purchase", ticker=w.event["A"][2], category=w.category)
    m = call_tool(w, "B", "spending_before_after_purchase", ticker=ghost, category=w.category)
    assert blob(f).replace(w.event["A"][2], "<id>") == blob(m).replace(ghost, "<id>"), (
        "B asking about A's ticker must answer like a ticker that exists nowhere")


ID_CASES: list = [
    IdCase("id-platform-detail", _platform_detail),
    IdCase("id-portfolio-events", _portfolio_events),
    IdCase("id-thread-detail", _thread_detail),
    IdCase("id-thread-stream", _thread_stream),
    IdCase("id-query-stream", _query_stream),
    IdCase("id-transactions-account", _transactions_account),
    IdCase("id-tool-spending_before_after_purchase", _tool_ticker),
]


@pytest.mark.parametrize("case", ID_CASES, ids=[c.id for c in ID_CASES])
def test_foreign_id_same_as_missing(authed, leak_world, monkeypatch, case):
    case.run(authed, leak_world, monkeypatch)


# ---------------------------------------------------------------------------
# No user in context (D-08, D-09)
# ---------------------------------------------------------------------------

_MIN_ARGS = {
    "spending_in_category": {"category": "x"},
    "spending_before_after_purchase": {"ticker": "X", "category": "x"},
    "compare_periods": {"period_a": "last_month", "period_b": "this_month"},
}


@pytest.mark.parametrize("name", sorted(READ_TOOL_NAMES), ids=[f"nouser-{n}" for n in sorted(READ_TOOL_NAMES)])
def test_no_user_raises(name):
    token = scope.CURRENT_USER_ID.set(None)
    try:
        with pytest.raises(RuntimeError, match="no user in context"):
            TOOLS[name](**_MIN_ARGS.get(name, {}))
    finally:
        scope.CURRENT_USER_ID.reset(token)


# ---------------------------------------------------------------------------
# Fan-out, same-name and manual-price cases
# ---------------------------------------------------------------------------


def test_shared_account_counted_once(leak_world):
    w = leak_world
    shared = w.accts["shared"]
    for v in ("A", "B", "C"):
        rows = call_tool(w, v, "account_balances")["rows"]
        mine = [r for r in rows if r["id"] == shared.id]
        assert len(mine) == 1, f"viewer {v}: the shared account lists {len(mine)} times"
        assert mine[0]["current_balance"] == float(w.balance("shared")), f"viewer {v}: shared balance"
    want = w.balance("A_priv") + w.balance("A_same") + w.balance("shared")
    assert _dec(call_tool(w, "A", "net_worth")["liquid_total"]) == want, "A's liquid total"


@pytest.mark.parametrize("where", ["liquid-balances", "networth-history"])
def test_same_name_accounts_stay_apart(leak_world, authed, where):
    w = leak_world
    same = w.accts["A_same"].name
    if where == "liquid-balances":
        rows = [r for r in call_tool(w, "A", "account_balances")["rows"] if r["name"] == same]
        assert [(r["id"], r["current_balance"]) for r in rows] == [
            (w.accts["A_same"].id, float(w.balance("A_same")))], "A sees only A's same-name account"
    else:
        last = _trend_run(authed, w, "A")["rows"][-1]["liquid"]["by_account"]
        assert last.get(same) is not None and _dec(last[same]) == w.balance("A_same"), (
            "A's same-name series merged with B's")


def test_name_collision_gets_id_suffix(leak_world, authed):
    w = leak_world
    name = w.accts["shared"].name
    later = max(w.accts["shared"].id, w.accts["B_clash"].id)
    keys = set(_trend_run(authed, w, "B")["rows"][-1]["liquid"]["by_account"] or {})
    assert {name, f"{name} ({later})"} <= keys, f"B sees two accounts named alike, got {sorted(keys)}"


def test_manual_price_is_per_owner(leak_world, authed):
    w = leak_world

    def held(v):
        body = _ok(get(authed, w, v, "/investments/summary"))
        return next(h for g in body["groups"] for h in g["holdings"] if h["ticker"] == w.shared_ticker)

    a, b = held("A"), held("B")
    assert (_dec(a["current_price"]), a["price_source"]) == (w.p_manual, "manual"), "A's own manual price"
    assert _dec(b["current_price"]) == w.p_fetched and b["price_source"] != "manual", (
        "B must be valued at the fetched price, never A's manual one")
