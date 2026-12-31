"""
Phase 48: the acting user reaches a real scoped read through each execution hop (D-10).

The probe-app proofs for sync routes, async routes, asyncio.to_thread and anyio's worker
threads live in test_scope.py; these run account_balances, the first scoped read, through
the hops the app really uses: the agent tool wrapper, the chat pump and /mcp. All values
are synthetic (leak_world, monai_test).
"""

import asyncio
import json

import pytest

from backend import query, scope, users
from backend.tests.chat_stubs import StubLLM, _install_stub_workflow
from backend.tests.leak_fixture import leak_world  # noqa: F401  (fixture)
from backend.tests.test_mcp import _mcp_session, _tools_call
from backend.tests.test_threads_api import _events
from backend.tools import TOOLS


def _blob(body) -> str:
    return json.dumps(body, default=str)


def _assert_only_mine(w, v: str, text_: str) -> None:
    assert w.accts[f"{v}_priv"].name in text_, f"viewer {v}: own account missing"
    leaked = sorted(t for t in w.hidden_tokens(v) if t in text_)
    assert not leaked, f"viewer {v} sees tokens that are not theirs: {leaked}"


def test_llm_tool_hop_carries_user(leak_world):  # noqa: F811
    w = leak_world
    tool = query._llm_tool("account_balances", TOOLS["account_balances"])

    async def run():
        token = scope.CURRENT_USER_ID.set(w.uid["B"])
        try:
            return await tool.acall()
        finally:
            scope.CURRENT_USER_ID.reset(token)

    out = asyncio.run(run())
    _assert_only_mine(w, "B", _blob(out.raw_output))


def test_chat_pump_tool_call_carries_user(leak_world, authed, monkeypatch):  # noqa: F811
    w = leak_world
    monkeypatch.setattr(query, "_ACTIVE", {})
    monkeypatch.setattr(query, "_LAST", {})
    llm = StubLLM(mode="script", script=[[("account_balances", {})]])
    _install_stub_workflow(monkeypatch, llm, extra_tools={"account_balances": TOOLS["account_balances"]})
    r = authed.post("/query-stream", json={"question": "zz48 balances"}, headers=w.headers["B"])
    assert r.status_code == 200, r.text
    events = _events(r.text)
    answer = next(e for e in events if e["type"] == "answer")
    results = [s["result"] for s in answer["trace"] if s.get("tool") == "account_balances"]
    assert results, f"the scripted tool call did not run: {[e['type'] for e in events]}"
    _assert_only_mine(w, "B", _blob(results))


def test_mcp_read_answers_for_admin_only(leak_world, client, api_key):  # noqa: F811
    """A key-only /mcp call acts as the admin, who has no read-all (D-07)."""
    w = leak_world
    token = scope.CURRENT_USER_ID.set(None)
    try:
        with client:
            hdr = _mcp_session(client, api_key)
            res = _tools_call(client, hdr, "account_balances", {})
    finally:
        scope.CURRENT_USER_ID.reset(token)
    assert res["isError"] is False, res
    leaked = sorted(t for t in w.hidden_tokens("D") if t in _blob(res))
    assert not leaked, f"the admin sees tokens that are not theirs: {leaked}"


# ---------------------------------------------------------------------------
# Hand-run scripts name the admin explicitly (D-11)
# ---------------------------------------------------------------------------


def test_admin_user_id_is_the_active_admin(_admin_id, monkeypatch):
    assert users.admin_user_id() == _admin_id
    monkeypatch.setattr(users, "principal_for", lambda token: None)
    with pytest.raises(RuntimeError, match="no active admin"):
        users.admin_user_id()


@pytest.mark.parametrize("script", ["close_zero_positions", "backfill_coin_fees", "convert_platform_to_usd"])
def test_hand_run_script_acts_as_admin(leak_world, _admin_id, monkeypatch, capsys, script):  # noqa: F811
    import importlib

    mod = importlib.import_module(f"backend.{script}")
    seen: list = []
    real = mod.run

    def recorder(*a, **kw):
        seen.append(scope.CURRENT_USER_ID.get())
        return real(*a, **kw)

    monkeypatch.setattr(mod, "run", recorder)
    pid = str(leak_world.platform_id["A"])
    argv = {"close_zero_positions": [], "backfill_coin_fees": ["--platform-id", pid, "--ticker", "zz48none"],
            "convert_platform_to_usd": ["--platform-id", pid]}[script]
    token = scope.CURRENT_USER_ID.set(None)
    try:
        mod.main(argv)  # dry run; whatever the work function reports, it ran
    finally:
        scope.CURRENT_USER_ID.reset(token)
    capsys.readouterr()
    assert seen == [_admin_id], f"{script} ran as {seen}"


# ---------------------------------------------------------------------------
# Scheduler jobs act as the admin explicitly (D-10, D-11, D-11a)
# ---------------------------------------------------------------------------

_JOBS = {
    "daily_fx_warm_job": ("backend.fx", "warm_recent_rates", 0),
    "daily_attachment_purge_job": ("backend.attachments", "purge_expired", 0),
}


def _stub_jobs(monkeypatch, target: str, name: str, ret, seen: list) -> None:
    """No DB session, no price fetch; the job's inner callee records who it ran as."""
    import contextlib
    import importlib
    from unittest import mock

    import backend.db

    @contextlib.contextmanager
    def fake_session():
        yield mock.MagicMock()

    def recorder(*a, **kw):
        seen.append(scope.CURRENT_USER_ID.get())
        return ret

    monkeypatch.setattr(backend.db, "get_session_sync", fake_session)
    monkeypatch.setattr(importlib.import_module(target), name, recorder)
    monkeypatch.setattr("backend.prices.refresh_all_prices", lambda *a, **kw: None)


@pytest.mark.parametrize("job", list(_JOBS))
def test_scheduler_job_runs_as_admin(job, _admin_id, monkeypatch):
    from backend import scheduler

    seen: list = []
    _stub_jobs(monkeypatch, *_JOBS[job][:2], _JOBS[job][2], seen)
    token = scope.CURRENT_USER_ID.set(None)  # a scheduler thread starts with no user
    try:
        getattr(scheduler, job)()
    finally:
        scope.CURRENT_USER_ID.reset(token)
    assert seen == [_admin_id], f"{job} ran as {seen}"


@pytest.mark.parametrize("job,target,name", [
    ("daily_portfolio_snapshot_job", "backend.portfolio", "snapshot_all_holdings"),
    ("daily_bond_proposals_job", "backend.bonds", "propose_due"),
])
def test_per_user_job_runs_once_per_active_user(job, target, name, monkeypatch):
    from backend import scheduler, users

    seen: list = []
    _stub_jobs(monkeypatch, target, name, 0, seen)
    token = scope.CURRENT_USER_ID.set(None)
    try:
        getattr(scheduler, job)()
    finally:
        scope.CURRENT_USER_ID.reset(token)
    assert seen == users.active_user_ids(), f"{job} ran as {seen}"


def test_background_snapshot_job_runs_as_request_user(leak_world, _admin_id, api_key, monkeypatch):  # noqa: F811
    from fastapi import BackgroundTasks, Depends, FastAPI
    from fastapi.testclient import TestClient

    from backend import auth, scheduler

    seen: list = []
    _stub_jobs(monkeypatch, "backend.portfolio", "snapshot_all_holdings", {}, seen)
    app = FastAPI()

    @app.post("/trade", dependencies=[Depends(auth.current_user)])
    def trade(background: BackgroundTasks):
        background.add_task(scheduler.refresh_today_snapshot_job, scope.current_user_id())
        return {"ok": True}

    w = leak_world
    c = TestClient(app, headers={"MONAI_API_KEY": api_key, **w.headers["B"]})
    assert c.post("/trade").status_code == 200
    assert w.uid["B"] != _admin_id
    assert seen == [w.uid["B"]], f"the background job ran as {seen}, request user was {w.uid['B']}"
