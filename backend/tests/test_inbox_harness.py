"""Phase 50 half of the two-user leak harness (D-01), committed red before any Phase 50 code.

Proposals, the Inbox, chat, background jobs and monai's MCP server act per user. Every case runs on
a fresh `inbox_world` (function scope), because a red decision really applies: approving a
proposal nobody may approve yet changes rows, and a shared world would let later cases pass or
fail for the wrong reason. The Phase 49 rows come with it (A, B, C, D, the shared account), plus
the admin's shared account, an MCP proposal, B's coupon leg and A's proposals made through the
real proposers (leak_fixture.seed_inbox_extras).

ISOLATION_CASES fail until the plan that owns their id prefix lands (aud-, prop-: 50-02, 50-04;
attr-: 50-05; mcp-: 50-02; chat-: 50-06, 50-07; job-: 50-08; mask-: 50-09) and turn green then.
GUARD_CASES pass now and must keep passing: they pin rules that already hold.

Adding a case: write `(authed, w, monkeypatch) -> None` with its own asserts, give it an id with
one of those prefixes and append an InboxCase to ISOLATION_CASES or GUARD_CASES. The harness is
never made green by weakening it: a later plan may fix a harness bug, never drop a case, a viewer,
a counted table or a parity check.
"""

import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest
from sqlalchemy import text

from backend import config, mcp_writes, scope, tools
from backend.db import SessionLocal, engine
from backend.tests.leak_fixture import _draw_amounts, inbox_world  # noqa: F401  (fixture)
from backend.tests.leak_fixture import VIEWERS
from backend.tests.test_leak_harness import _no_price_refresh, _parity, blob  # noqa: F401  (_no_price_refresh is autouse)
from backend.tests.test_sharing import username
from backend.tests.test_write_leak_harness import (
    _approver, _stub_ingest, _upload, assert_unchanged, counts, foreign_vs_missing, row, send,
)


@dataclass
class InboxCase:
    id: str
    run: Callable  # (authed, world, monkeypatch) -> None, asserts


def items(authed, w, v: str, status: str = "pending", **kw) -> list:
    """The proposals viewer v sees in GET /proposals (`headers` adds the approver key)."""
    r = send(authed, w, v, "GET", "/proposals", params={"status": status}, **kw)
    assert r.status_code == 200, f"GET /proposals as {v}: {r.status_code} {r.text[:160]}"
    return r.json()


def listed(authed, w, v: str, status: str = "pending") -> list:
    """The proposal ids viewer v sees in GET /proposals."""
    return [p["id"] for p in items(authed, w, v, status)]


def item(authed, w, v: str, pid, status: str = "pending", **kw) -> dict:
    """One proposal as viewer v sees it; fails when it is not listed."""
    got = [p for p in items(authed, w, v, status, **kw) if p["id"] == str(pid)]
    assert got, f"viewer {v} does not see proposal {pid} ({status})"
    return got[0]


def pending_count(authed, w, v: str) -> int:
    r = send(authed, w, v, "GET", "/proposals/counts")
    assert r.status_code == 200, f"GET /proposals/counts as {v}: {r.status_code} {r.text[:160]}"
    return r.json()["pending"]


# ---------------------------------------------------------------------------
# aud-: who sees and decides a proposal
# ---------------------------------------------------------------------------


def aud_shared_reaches_members(authed, w, mp):
    """A's proposal that names only the shared account reaches A, B and C, never D; counts agree."""
    pid = str(w.inbox.shared_prop)
    for v in ("A", "B", "C"):
        assert pid in listed(authed, w, v), f"viewer {v} is a member of the shared account but the proposal is missing"
    assert pid not in listed(authed, w, "D"), "D belongs to nothing and must not see it"
    for v in ("A", "B", "C", "D"):
        assert pending_count(authed, w, v) == len(listed(authed, w, v)), f"viewer {v}: badge differs from the list"


NOT_FOUND = "Proposal not found"
LOST_ACCESS = "You no longer have access to an account this change touches. Nothing was changed."


def decide(authed, w, mp, v: str, pid, action: str = "approve"):
    """approve or reject `pid` as viewer v with the approver key."""
    return send(authed, w, v, "POST", f"/proposals/{pid}/{action}", headers=_approver(mp))


def shared_proposal(w, v: str = "A", day: str = "1995-11-16"):
    """A further proposal naming only the shared account, made through the real proposer as v."""
    with scope.as_user(w.uid[v]):
        out = tools.propose_add_transaction(day, -_draw_amounts(1)[0], w.accts["shared"].name,
                                            merchant=f"zz50 more {w.hex}")
    return uuid.UUID(out["proposal_id"])


def new_record(w, merchant: str) -> dict:
    """The transaction an applied proposal created, found by its merchant."""
    with engine.connect() as c:
        r = c.execute(text("SELECT id, created_by_user_id FROM transactions WHERE merchant = :m"),
                      {"m": merchant}).mappings().all()
    assert len(r) == 1, f"expected exactly one record named {merchant!r}, found {len(r)}"
    return dict(r[0])


def aud_leave_drops(authed, w, mp):
    """C sees the shared proposal, leaves the shared account, and it is gone from C's list and badge."""
    pid, shared = str(w.inbox.shared_prop), w.accts["shared"].id
    assert pid in listed(authed, w, "C"), "C is a member and should see the shared proposal"
    left = send(authed, w, "C", "DELETE", f"/accounts/{shared}/members/{w.uid['C']}")
    assert left.status_code < 300, f"C could not leave: {left.status_code} {left.text[:120]}"
    assert pid not in listed(authed, w, "C"), "a proposal on an account C left is still in C's Inbox"
    assert pending_count(authed, w, "C") == len(listed(authed, w, "C")), "C's badge differs from C's list"
    foreign_vs_missing(lambda i: decide(authed, w, mp, "C", i), w.inbox.shared_prop, "proposals", mid=uuid.uuid4())


def aud_first_wins(authed, w, mp):
    """C approves first: 200, C is author and decider; B's approve and B's reject read 409 naming C."""
    pid, merchant = w.inbox.shared_prop, f"zz50 shared {w.hex}"
    r = decide(authed, w, mp, "C", pid)
    assert r.status_code == 200, f"C is a member and may approve: {r.status_code} {r.text[:160]}"
    assert new_record(w, merchant)["created_by_user_id"] == w.uid["C"], "the record is authored by the approver"
    assert row("proposals", pid)["decided_by_user_id"] == w.uid["C"]
    c = username(w, "C")
    want = {"detail": f"Already approved by {c}", "status": "confirmed", "decided_by": c}
    for action in ("approve", "reject"):
        late = decide(authed, w, mp, "B", pid, action)
        assert (late.status_code, late.json()) == (409, want), f"B's {action}: {late.status_code} {late.text[:200]}"


def aud_first_wins_reject(authed, w, mp):
    """B rejects first; C's approve then reads 409 naming B."""
    pid = w.inbox.shared_prop
    r = decide(authed, w, mp, "B", pid, "reject")
    assert r.status_code == 200, f"B is a member and may reject: {r.status_code} {r.text[:160]}"
    b = username(w, "B")
    late = decide(authed, w, mp, "C", pid)
    assert (late.status_code, late.json()) == (
        409, {"detail": f"Already rejected by {b}", "status": "rejected", "decided_by": b}), late.text[:200]


def aud_skip_row_member(authed, w, mp):
    """C may skip a row of a shared proposal."""
    pid = w.inbox.shared_prop
    r = send(authed, w, "C", "PATCH", f"/proposals/{pid}/rows/0", json={"skip": True}, headers=_approver(mp))
    assert r.status_code == 200, f"C is a member and may skip a row: {r.status_code} {r.text[:160]}"
    assert row("proposals", pid)["payload"]["rows"][0]["skip"] is True


def _lock_waiting() -> bool:
    with engine.connect() as c:
        return c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                              "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()")).scalar_one() > 0


def approve_while_locked(authed, w, mp, pid, during=None):
    """C approves `pid` in a worker thread while this test holds the row lock; `during` runs once C
    waits on it. The wait is polled in pg_stat_activity (5 s cap), never slept for."""
    h = _approver(mp)
    lock = engine.connect()
    try:
        lock.execute(text("SELECT id FROM proposals WHERE id = :i FOR UPDATE"), {"i": pid})
        with ThreadPoolExecutor(1) as ex:
            fut = ex.submit(send, authed, w, "C", "POST", f"/proposals/{pid}/approve", headers=h)
            deadline = time.monotonic() + 5
            while not fut.done() and not _lock_waiting() and time.monotonic() < deadline:
                time.sleep(0.05)
            waited = _lock_waiting()
            if waited and during:
                during()
            lock.rollback()
            r = fut.result(timeout=30)
    finally:
        lock.rollback()
        lock.close()
    assert waited, f"C's approve never waited on the proposal row lock: {r.status_code} {r.text[:120]}"
    return r


def aud_lock_recheck(authed, w, mp):
    """The audience is checked after the row lock: a membership removed while C waits is honoured."""
    control = approve_while_locked(authed, w, mp, w.inbox.shared_prop)
    assert control.status_code == 200, f"with membership kept C's approve applies: {control.status_code}"
    second = shared_proposal(w)

    def leave():
        with engine.begin() as c:
            c.execute(text("DELETE FROM account_members WHERE account_id = :a AND user_id = :u"),
                      {"a": w.accts["shared"].id, "u": w.uid["C"]})

    r = approve_while_locked(authed, w, mp, second, during=leave)
    assert (r.status_code, r.json()["detail"]) == (404, NOT_FOUND), f"{r.status_code} {r.text[:160]}"
    assert row("proposals", second)["status"] == "pending"


def aud_apply_lost_access(authed, w, mp):
    """C's own proposal on the shared account is refused at apply time once C has lost access."""
    pid = shared_proposal(w, "C")
    with engine.begin() as c:
        c.execute(text("DELETE FROM account_members WHERE account_id = :a AND user_id = :u"),
                  {"a": w.accts["shared"].id, "u": w.uid["C"]})
    before = counts()
    r = decide(authed, w, mp, "C", pid)
    assert (r.status_code, r.json().get("detail")) == (422, LOST_ACCESS), f"{r.status_code} {r.text[:200]}"
    assert row("proposals", pid)["status"] == "pending"
    assert_unchanged(before, counts())


def aud_session_required(authed, w, mp):
    """The API and approver keys alone are not a user: no session, no decision."""
    pid = w.inbox.mcp_prop
    keys = _approver(mp)
    calls = (("PATCH", f"/proposals/{pid}/rows/0", {"json": {"skip": True}}),
             ("POST", f"/proposals/{pid}/reject", {}), ("POST", f"/proposals/{pid}/approve", {}))
    for method, path, kw in calls:
        r = authed.request(method, path, headers=keys, **kw)  # no X-Monai-Session
        assert r.status_code == 401, f"{method} {path} with keys only answered {r.status_code} {r.text[:120]}"
        assert row("proposals", pid)["status"] == "pending", f"{method} {path} changed the proposal"


def aud_mcp_code_hidden(authed, w, mp):
    """The MCP confirm code goes to the proposal's creator only, even when a member sees the card."""
    pid, keys = w.inbox.mcp_prop, _approver(mp)
    mine = item(authed, w, "ADMIN", pid, headers=keys)
    assert mine.get("code"), "the admin's own listing carries the confirm code"
    theirs = item(authed, w, "C", pid, headers=keys)
    assert "code" not in theirs, "a member's listing must not carry the creator's confirm code"


def aud_provenance_hidden(authed, w, mp):
    """Thread link and request snippet go to the thread's owner only (D-12, the folded WR-03 item)."""
    pid = w.inbox.shared_prop
    c_view = item(authed, w, "C", pid)
    assert (c_view["thread_id"], c_view["request"]) == (None, None), "C sees A's chat text or thread link"
    a_view = item(authed, w, "A", pid)
    assert a_view["thread_id"] == str(w.thread["A"][0]) and a_view["request"] == w.thread["A"][2], (
        "A's own card keeps the thread link and the request")


def aud_attribution(authed, w, mp):
    """Who proposed and who decided, and whether the audience is wider than the creator (D-10)."""
    pid = w.inbox.shared_prop
    seen = item(authed, w, "C", pid)
    assert (seen.get("created_by"), seen.get("shared")) == (username(w, "A"), True), seen
    assert item(authed, w, "A", w.proposal["A"][0]).get("shared") is False, "A's own private proposal is not shared"
    r = decide(authed, w, mp, "C", pid)
    assert r.status_code == 200, f"C approves: {r.status_code} {r.text[:160]}"
    done = item(authed, w, "B", pid, status="confirmed")
    assert done.get("decided_by") == username(w, "C"), done


def attr_records_proposed_by(authed, w, mp):
    """The record keeps the author (the approver) and names the proposer (D-11)."""
    pid, merchant = w.inbox.shared_prop, f"zz50 shared {w.hex}"
    r = decide(authed, w, mp, "C", pid)
    assert r.status_code == 200, f"C approves: {r.status_code} {r.text[:160]}"
    rows = send(authed, w, "B", "GET", "/transactions", params={"account_id": w.accts["shared"].id, "limit": 500}).json()
    mine = [t for t in rows if t["merchant"] == merchant]
    assert len(mine) == 1, f"B sees {len(mine)} rows named {merchant!r}"
    assert (mine[0]["created_by"], mine[0].get("proposed_by")) == (username(w, "C"), username(w, "A")), mine[0]


# --- mcp-: the admin's MCP tools act on the admin's own proposals only -------------------------


def outcome(fn, *a, **k) -> str:
    try:
        return f"OK {fn(*a, **k)}"
    except Exception as e:  # ToolError text is the contract
        return f"ERR {e}"


def mcp_foreign(w, call):
    """The admin aims an MCP tool at A's private chat proposal and at a uuid that exists nowhere."""
    foreign, missing = w.proposal["A"][0], uuid.uuid4()
    before, target = counts(), row("proposals", foreign)
    with scope.as_user(w.uid["ADMIN"]):
        f, m = outcome(call, str(foreign)), outcome(call, str(missing))
    assert f.replace(str(foreign), "<id>") == m.replace(str(missing), "<id>"), (
        f"a foreign proposal must answer like a missing one: {f!r} vs {m!r}")
    assert_unchanged(before, counts())
    assert row("proposals", foreign) == target, "the foreign proposal changed"


def mcp_reject_foreign(authed, w, mp):
    mcp_foreign(w, mcp_writes.reject_proposal)


def mcp_confirm_foreign(authed, w, mp):
    mcp_foreign(w, lambda pid: mcp_writes.confirm_proposal(pid, "ABC234"))


def mcp_replace_foreign(authed, w, mp):
    def replace(pid):
        row_ = mcp_writes.TxnRow(date="1995-11-17", amount=-1000, account=f"zz50 admin shared {w.hex}")
        return mcp_writes.propose_transactions([row_], replaces=pid)

    mcp_foreign(w, replace)


def mcp_supersede_upload_foreign(authed, w, mp):
    """B naming A's attachment id does not supersede A's pending upload proposal."""
    with engine.begin() as c:
        att = c.execute(text("SELECT id FROM attachments WHERE thread_id = :t"), {"t": w.thread["A"][0]}).scalar_one()
        pid = c.execute(
            text("INSERT INTO proposals (id, token, operation, payload, status, expires_at, channel, "
                 "created_by_user_id) VALUES (:i, :tok, 'add_transaction', CAST(:p AS jsonb), 'pending', "
                 "now() + interval '1 day', 'upload', :o) RETURNING id"),
            {"i": uuid.uuid4(), "tok": f"zz50tok{w.hex}", "o": w.uid["A"],
             "p": '{"operation": "add_transaction", "rows": [], "attachment": {"id": "%s"}}' % att}).scalar_one()
    with scope.as_user(w.uid["B"]), SessionLocal() as db:
        mcp_writes._supersede_upload(db, str(att))
        db.commit()
    assert row("proposals", pid)["status"] == "pending", "B superseded A's upload proposal"


# --- mask-: a coupon leg on a platform the viewer doesn't own never names its ticker -------------


def _masked_tool(w, name: str, **kw):
    tx_id, _, ticker = w.inbox.coupon
    with scope.as_user(w.uid["C"]):
        out = getattr(tools, name)(tx_id, **kw)
    assert "proposal_id" in out, f"C may propose on a record in a shared account: {out}"
    stored = row("proposals", out["proposal_id"])["payload"]
    assert ticker not in blob(out), f"{name} returned B's ticker to C"
    assert ticker not in blob(stored), f"{name} stored B's ticker in C's proposal"
    with scope.as_user(w.uid["B"]):
        own = getattr(tools, name)(tx_id, **kw)
    assert ticker in blob(own), "the platform's owner still sees the raw merchant"


def mask_propose_edit(authed, w, mp):
    _masked_tool(w, "propose_edit_transaction", notes=f"zz50 note {w.hex}")


def mask_propose_delete(authed, w, mp):
    _masked_tool(w, "propose_delete_transaction")


def mask_q_filter(authed, w, mp):
    """The q filter matches what C is shown, so a ticker can't be probed through it."""
    tx_id, _, ticker = w.inbox.coupon
    r = send(authed, w, "C", "GET", "/transactions", params={"q": ticker, "limit": 500})
    assert r.status_code == 200, r.text[:160]
    assert tx_id not in [t["id"] for t in r.json()], "q=<ticker> finds B's coupon leg for C"


def mask_mcp_duplicate(authed, w, mp):
    """A duplicate match shows the masked label, in the tool's answer and in the Inbox."""
    tx_id, _, ticker = w.inbox.coupon
    leg = row("transactions", tx_id)
    new = mcp_writes.TxnRow(date=leg["date"].date().isoformat(), amount=str(leg["amount"]),
                            account=w.accts["shared"].name)
    with scope.as_user(w.uid["C"]):
        out = mcp_writes.propose_transactions([new])
    assert ticker not in blob(out), "the MCP answer names B's ticker"
    matches = [m for d in out["duplicates"] for m in d["matches"] if m.get("id") == tx_id]
    assert [m["merchant"] for m in matches] == ["Investment income"], matches
    shown = item(authed, w, "C", out["proposal_id"])
    assert ticker not in blob(shown), "the Inbox card names B's ticker"


# --- guards: rules that already hold -----------------------------------------------------------


def _creator_only(authed, w, mp, pid):
    pid = str(pid)
    assert pid in listed(authed, w, "A"), "the creator sees it"
    for v in ("B", "C", "D"):
        assert pid not in listed(authed, w, v), f"viewer {v} sees a proposal that touches more than the shared account"
    for v in ("A", "B", "C", "D"):
        assert pending_count(authed, w, v) == len(listed(authed, w, v)), f"viewer {v}: badge differs from the list"


def aud_mixed_creator_only(authed, w, mp):
    _creator_only(authed, w, mp, w.inbox.mixed_prop)


def aud_funded_creator_only(authed, w, mp):
    _creator_only(authed, w, mp, w.inbox.funded_prop)


def aud_outside_404(authed, w, mp):
    """Outside the audience, every decision answers like a uuid that exists nowhere."""
    h = _approver(mp)
    shared, mixed = w.inbox.shared_prop, w.inbox.mixed_prop
    for call in (
        lambda i: send(authed, w, "D", "POST", f"/proposals/{i}/approve", headers=h),
        lambda i: send(authed, w, "D", "POST", f"/proposals/{i}/reject", headers=h),
        lambda i: send(authed, w, "D", "PATCH", f"/proposals/{i}/rows/0", json={"skip": True}, headers=h),
    ):
        foreign_vs_missing(call, shared, "proposals", mid=uuid.uuid4())
    foreign_vs_missing(lambda i: send(authed, w, "B", "POST", f"/proposals/{i}/approve", headers=h),
                       mixed, "proposals", mid=uuid.uuid4())


def prop_confirm_foreign(authed, w, mp):
    """B's token confirm of A's private chat proposal, with its real token, answers like a missing id."""
    pid = w.proposal["A"][0]
    token = row("proposals", pid)["token"]
    foreign_vs_missing(
        lambda i: send(authed, w, "B", "POST", f"/proposals/{i}/confirm", json={"token": token}),
        pid, "proposals", mid=uuid.uuid4())


# --- chat-: runs, the load cap, external MCP --------------------------------------------------


def chat_stub(mp):
    """Fresh run registries and a stub LLM, so a turn runs for real without a model call."""
    import backend.query as q
    from backend.tests.chat_stubs import StubLLM

    mp.setattr(q, "_ACTIVE", {})
    mp.setattr(q, "_LAST", {})
    mp.setattr(q, "_agent_workflows", {})
    mp.setattr(q, "_get_llm", lambda: StubLLM())
    return q


def drain(q, seconds: float = 5) -> None:
    """A finished turn frees its slot just after the response ends; wait for it before teardown."""
    end = time.monotonic() + seconds
    while q._ACTIVE and time.monotonic() < end:
        time.sleep(0.05)


def ask(authed, w, v: str, thread_id=None, question: str = "zz50 hello"):
    body = {"question": question, **({"thread_id": str(thread_id)} if thread_id else {})}
    return send(authed, w, v, "POST", "/query-stream", json=body)


def chat_cancel_foreign(authed, w, mp):
    """B's Stop on A's run answers like a run id that exists nowhere, and A's run keeps going."""
    q = chat_stub(mp)
    a_thread = w.thread["A"][0]
    with scope.as_user(w.uid["A"]):
        run = q.start_run(str(a_thread))
    run.thread_id = a_thread
    missing = uuid.uuid4()
    f = send(authed, w, "B", "POST", f"/query-stream/{run.id}/cancel")
    m = send(authed, w, "B", "POST", f"/query-stream/{missing}/cancel")
    _parity(f, run.id, m, missing)
    assert run.stopped is False, "B stopped A's run"


def chat_cap_503(authed, w, mp):
    """With the global run cap reached a new question answers 503 busy; a compaction does not count."""
    import backend.chat_service as cs

    q = chat_stub(mp)
    mp.setattr(config, "MAX_ACTIVE_RUNS", 1, raising=False)
    try:
        with scope.as_user(w.uid["A"]):
            q.start_run(str(w.thread["A"][0]))
        r = ask(authed, w, "B")
        assert (r.status_code, r.headers.get("Retry-After")) == (503, "60"), (
            f"B's question at the cap: {r.status_code} Retry-After={r.headers.get('Retry-After')} {r.text[:120]}")
        busy = ask(authed, w, "A", w.thread["A"][0])
        assert busy.status_code == 409, f"A's own busy thread still answers 409: {busy.status_code}"
        q._ACTIVE.clear()
        mp.setattr(cs, "_COMPACTING", {f"zz50-{w.hex}"})
        ok = ask(authed, w, "B")
        assert ok.status_code == 200, f"a compaction is not an active run: {ok.status_code} {ok.text[:120]}"
    finally:
        q._ACTIVE.clear()
        drain(q)


def chat_non_admin_no_ext(authed, w, mp):
    """A member's turn never opens external MCP, whatever its thread selected; the admin's does."""
    from backend import mcp_client

    q = chat_stub(mp)
    opened: list = []

    class _Session:
        tools: list = []
        notices: list = []

        async def aclose(self):
            return None

    async def fake_open(thread_id):
        opened.append(str(thread_id))
        return _Session()

    mp.setattr(mcp_client.ExtSession, "open", fake_open)
    slug, admin_thread = f"zz50-{w.hex}", None
    try:
        with engine.begin() as c:  # fresh threads: a thread holding an attachment never gets external tools
            server = c.execute(text("INSERT INTO mcp_servers (slug, transport, url, enabled) "
                                    "VALUES (:s, 'http', 'http://127.0.0.1:9/zz50', true) RETURNING id"), {"s": slug}).scalar_one()
            threads = {v: c.execute(text("INSERT INTO threads (title, user_id) VALUES (:t, :u) RETURNING id"),
                                    {"t": f"zz50 {v} ext {w.hex}", "u": w.uid[v]}).scalar_one() for v in ("B", "ADMIN")}
            for tid in threads.values():
                c.execute(text("INSERT INTO thread_mcp_servers (thread_id, server_id) VALUES (:t, :s)"),
                          {"t": tid, "s": server})
        admin_thread = threads["ADMIN"]
        for v in ("ADMIN", "B"):
            r = ask(authed, w, v, threads[v])
            assert r.status_code == 200, f"{v}'s turn: {r.status_code} {r.text[:120]}"
            drain(q)
        assert str(threads["ADMIN"]) in opened, "the admin's turn opens the thread's external servers"
        assert str(threads["B"]) not in opened, "a non-admin's turn opened external MCP"
    finally:
        drain(q)
        with engine.begin() as c:
            c.execute(text("DELETE FROM mcp_servers WHERE slug = :s"), {"s": slug})
            if admin_thread:
                c.execute(text("DELETE FROM messages WHERE thread_id = :t"), {"t": admin_thread})
                c.execute(text("DELETE FROM threads WHERE id = :t"), {"t": admin_thread})


def chat_ext_call_foreign_thread(authed, w, mp):
    """Even the admin deciding a call on B's thread answers like a thread that exists nowhere."""
    b_thread, missing, call = w.thread["B"][0], uuid.uuid4(), uuid.uuid4()
    with engine.begin() as c:
        c.execute(text("INSERT INTO ext_calls (id, thread_id, turn_id, server_slug, tool, args, args_sha256, "
                       "destination, leaves_machine, expires_at) VALUES (:i, :t, :u, 'zz50', 'zz50tool', "
                       "CAST('{}' AS jsonb), :h, 'zz50', false, now() + interval '1 day')"),
                  {"i": call, "t": b_thread, "u": uuid.uuid4(), "h": "0" * 64})
    before = row("ext_calls", call)

    def post(tid):
        return send(authed, w, "ADMIN", "POST", f"/threads/{tid}/ext-calls/{call}", json={"approve": True})

    _parity(post(b_thread), b_thread, post(missing), missing)
    assert row("ext_calls", call) == before, "the call on B's thread changed"


def chat_upload_own_thread(authed, w, mp):
    """C can't add a file to A's thread; a fresh thread naming the shared account works (D-14)."""
    _stub_ingest(mp)
    a_thread, shared = w.thread["A"][0], w.accts["shared"].id
    before = counts()
    r = _upload(authed, w, "C", a_thread, shared)
    assert r.status_code == 404, f"C on A's thread: {r.status_code} {r.text[:120]}"
    assert_unchanged(before, counts())
    fresh = uuid.uuid4()
    ok = _upload(authed, w, "C", fresh, shared)
    assert ok.status_code == 200, f"C on a new thread: {ok.status_code} {ok.text[:120]}"
    assert row("threads", fresh)["user_id"] == w.uid["C"]


def skill_applies_to_member(authed, w, mp):
    """A skill the admin enabled is in the catalog of a turn built for B (D-16)."""
    from backend import agent_loop, skills

    name = f"zz50-{w.hex}"
    with tempfile.TemporaryDirectory() as root:
        pack = Path(root) / name
        pack.mkdir()
        (pack / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when the owner asks for the zz50 review.\n---\nStep one: look.\n")
        mp.setenv("MONAI_SKILLS_DIR", root)
        (found,) = skills.scan()
        q = chat_stub(mp)
        try:
            r = send(authed, w, "ADMIN", "PUT", f"/skills/{name}", json={"enabled": True, "hash": found.hash})
            assert r.status_code == 200, f"the admin enables the skill: {r.status_code} {r.text[:120]}"
            with scope.as_user(w.uid["B"]):
                names = agent_loop.tools_for_turn("zz50 hello", [])
                prompt = q._get_agent_workflow(names).agents["Agent"].system_prompt
            assert "load_skill" in names and f"{name}: " in prompt, "B's turn does not carry the admin's skill catalog"
        finally:
            send(authed, w, "ADMIN", "PUT", f"/skills/{name}", json={"enabled": False})


# --- job-: scheduler jobs run per user ---------------------------------------------------------


def _history_ids() -> set:
    with engine.connect() as c:
        return set(c.execute(text("SELECT id FROM portfolio_value_history WHERE snapshot_date = CURRENT_DATE")).scalars())


def _drop_new_history(before: set) -> None:
    """Remove today's history rows a job case added to rows outside the world."""
    with engine.begin() as c:
        c.execute(text("DELETE FROM portfolio_value_history WHERE snapshot_date = CURRENT_DATE AND NOT (id = ANY(:b))"),
                  {"b": list(before)})


def job_snapshot_per_user(authed, w, mp):
    """The daily snapshot runs once per active user, a failure for A doesn't stop B, and a user's
    snapshot writes that user's platforms only."""
    from backend import portfolio, scheduler
    from backend.db import get_session_sync

    real = portfolio.snapshot_all_holdings
    seen: list = []

    def recorder(db):
        uid = scope.CURRENT_USER_ID.get()
        seen.append(uid)
        if uid == w.uid["A"]:
            raise RuntimeError("zz50 A's snapshot fails")
        return {}

    mp.setattr("backend.prices.refresh_all_prices", lambda *a, **k: None)
    mp.setattr(portfolio, "snapshot_all_holdings", recorder)
    token = scope.CURRENT_USER_ID.set(None)  # a scheduler thread starts with no user
    try:
        scheduler.daily_portfolio_snapshot_job()
    finally:
        scope.CURRENT_USER_ID.reset(token)
    assert all(seen.count(w.uid[v]) == 1 for v in VIEWERS), f"the snapshot ran as {seen}, not once per user"
    mp.setattr(portfolio, "snapshot_all_holdings", real)
    before = _history_ids()
    try:
        with scope.as_user(w.uid["B"]), get_session_sync() as db:
            real(db)
            db.commit()
        with engine.connect() as c:
            wrote = set(c.execute(text("SELECT DISTINCT platform_id FROM portfolio_value_history "
                                       "WHERE snapshot_date = CURRENT_DATE AND NOT (id = ANY(:b))"),
                                  {"b": list(before)}).scalars())
        assert w.platform_id["B"] in wrote, "B's snapshot wrote nothing for B's platform"
        assert w.platform_id["A"] not in wrote, "B's snapshot wrote rows for A's platform"
    finally:
        _drop_new_history(before)


def job_refresh_today_own_rows(authed, w, mp):
    """Refreshing today's snapshot for B rewrites B's rows and leaves A's alone."""
    from backend import scheduler

    before = _history_ids()
    try:
        ids = {}
        with engine.begin() as c:
            for v in ("A", "B"):
                ids[v] = c.execute(
                    text("INSERT INTO portfolio_value_history (snapshot_date, ticker, quantity, market_value, "
                         "cost_basis, currency, platform_id, owner_user_id) VALUES (CURRENT_DATE, :t, 1, :m, :m, "
                         "'IDR', :p, :o) RETURNING id"),
                    {"t": w.private_tickers(v)[0], "m": _draw_amounts(1)[0], "p": w.platform_id[v],
                     "o": w.uid[v]}).scalar_one()
        # the per-user signature is part of the fix: today's job takes no user and fails with a TypeError
        scheduler.refresh_today_snapshot_job(w.uid["B"])
        assert row("portfolio_value_history", ids["A"]) is not None, "B's refresh deleted A's row"
        assert row("portfolio_value_history", ids["B"]) is None, "B's own row was not rewritten"
    finally:
        _drop_new_history(before)


def job_bonds_per_user(authed, w, mp):
    """A bond proposal is created by the holding's owner for that owner alone, and the job runs per user."""
    from backend import bonds, fx, scheduler
    from backend.db import get_session_sync

    plat, ticker = w.platform_id["B"], f"ZZ50BOND{w.hex.upper()}"
    with engine.begin() as c:  # complete terms and a 1995 maturity: only the maturity proposal is due
        c.execute(text("INSERT INTO holdings (ticker, quantity, avg_cost, currency, asset_type, platform_id, "
                       "coupon_rate, coupon_day, maturity_date, coupon_tax_pct, coupon_account_id) "
                       "VALUES (:t, 1000000, 1, 'IDR', 'bond', :p, 6.5, 15, '1995-12-15', 10, :a)"),
                  {"t": ticker, "p": plat, "a": w.accts["B_priv"].id})

    def due() -> list:
        with engine.connect() as c:
            return [dict(r) for r in c.execute(
                text("SELECT id, created_by_user_id, scope_account_ids FROM proposals "
                     "WHERE channel = 'schedule' AND payload->>'key' LIKE :k"),
                {"k": f"maturity:{plat}:{ticker}:%"}).mappings()]

    for v in ("A", "B"):
        with scope.as_user(w.uid[v]), get_session_sync() as db:
            bonds.propose_due(db, fx._jakarta_today())
            db.commit()
        if v == "A":
            assert not due(), "A's run created a proposal for B's bond"
    (made,) = due()
    assert made["created_by_user_id"] == w.uid["B"] and not made["scope_account_ids"], made
    assert [str(made["id"]) in listed(authed, w, v) for v in VIEWERS] == [False, True, False, False], (
        "the bond proposal is in B's Inbox only")
    seen: list = []
    mp.setattr(bonds, "propose_due", lambda db, today: seen.append(scope.CURRENT_USER_ID.get()) or 0)
    token = scope.CURRENT_USER_ID.set(None)
    try:
        scheduler.daily_bond_proposals_job()
    finally:
        scope.CURRENT_USER_ID.reset(token)
    assert all(seen.count(w.uid[v]) == 1 for v in VIEWERS), f"the bond job ran as {seen}, not once per user"


ISOLATION_CASES: list = [
    # aud-: audience, decide path, first decision wins
    InboxCase("aud-shared-reaches-members", aud_shared_reaches_members),
    InboxCase("aud-leave-drops", aud_leave_drops),
    InboxCase("aud-first-wins", aud_first_wins),
    InboxCase("aud-first-wins-reject", aud_first_wins_reject),
    InboxCase("aud-skip-row-member", aud_skip_row_member),
    InboxCase("aud-lock-recheck", aud_lock_recheck),
    InboxCase("aud-apply-lost-access", aud_apply_lost_access),
    InboxCase("aud-session-required", aud_session_required),
    InboxCase("aud-mcp-code-hidden", aud_mcp_code_hidden),
    InboxCase("aud-provenance-hidden", aud_provenance_hidden),
    InboxCase("aud-attribution", aud_attribution),
    # attr-: the record names its proposer
    InboxCase("attr-records-proposed-by", attr_records_proposed_by),
    # mcp-: MCP tools act on the admin's own MCP proposals only
    InboxCase("mcp-reject-foreign", mcp_reject_foreign),
    InboxCase("mcp-confirm-foreign", mcp_confirm_foreign),
    InboxCase("mcp-replace-foreign", mcp_replace_foreign),
    InboxCase("mcp-supersede-upload-foreign", mcp_supersede_upload_foreign),
    # mask-: D-24 masking leftovers
    InboxCase("mask-propose-edit", mask_propose_edit),
    InboxCase("mask-propose-delete", mask_propose_delete),
    InboxCase("mask-q-filter", mask_q_filter),
    InboxCase("mask-mcp-duplicate", mask_mcp_duplicate),
    # chat-: runs and external MCP belong to their owner; the load cap
    InboxCase("chat-cancel-foreign", chat_cancel_foreign),
    InboxCase("chat-cap-503", chat_cap_503),
    InboxCase("chat-non-admin-no-ext", chat_non_admin_no_ext),
    InboxCase("chat-ext-call-foreign-thread", chat_ext_call_foreign_thread),
    # job-: scheduler jobs run per owner
    InboxCase("job-snapshot-per-user", job_snapshot_per_user),
    InboxCase("job-refresh-today-own-rows", job_refresh_today_own_rows),
    InboxCase("job-bonds-per-user", job_bonds_per_user),
]
GUARD_CASES: list = [
    InboxCase("aud-mixed-creator-only", aud_mixed_creator_only),
    InboxCase("aud-funded-creator-only", aud_funded_creator_only),
    InboxCase("aud-outside-404", aud_outside_404),
    InboxCase("prop-confirm-foreign", prop_confirm_foreign),
    InboxCase("chat-upload-own-thread", chat_upload_own_thread),
    InboxCase("skill-applies-to-member", skill_applies_to_member),
]


INBOX_CASE_IDS = frozenset(c.id for c in ISOLATION_CASES + GUARD_CASES)


@pytest.mark.parametrize("case", ISOLATION_CASES, ids=[c.id for c in ISOLATION_CASES])
def test_inbox_isolation(authed, inbox_world, monkeypatch, case):
    case.run(authed, inbox_world, monkeypatch)


@pytest.mark.parametrize("case", GUARD_CASES, ids=[c.id for c in GUARD_CASES])
def test_inbox_guard(authed, inbox_world, monkeypatch, case):
    case.run(authed, inbox_world, monkeypatch)
