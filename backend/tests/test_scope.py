"""
Phase 46: current_user resolves every caller to one user, and /auth/me, /auth/logout,
require_admin and scope.CURRENT_USER_ID behave.

Synthetic data only: non-admin users are `sam_<hex>` with no password (sessions are
minted directly); they are deleted in teardown and their sessions go with them. The
ContextVar proofs run on a throwaway probe app whose routes depend only on current_user.
"""

import asyncio
import secrets
import threading

import anyio
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.db import engine

_BAD = {"detail": "Invalid or expired session"}


@pytest.fixture(autouse=True)
def _no_user_in_context(_admin_in_context):
    """This module proves who the caller is, so it starts with no user, overriding conftest's admin context."""
    from backend import scope

    token = scope.CURRENT_USER_ID.set(None)
    yield
    scope.CURRENT_USER_ID.reset(token)


@pytest.fixture()
def make_user():
    ids: list[int] = []

    def _make(prefix: str = "sam", *, active: bool = True):
        name = f"{prefix}_{secrets.token_hex(3)}"
        with engine.begin() as c:
            uid = c.execute(
                text("INSERT INTO users (username, is_active) VALUES (:u, :a) RETURNING id"),
                {"u": name, "a": active},
            ).scalar_one()
        ids.append(uid)
        return uid, name

    yield _make
    with engine.begin() as c:
        for uid in ids:
            c.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid})


def _admin() -> tuple[int, str]:
    with engine.connect() as c:
        return tuple(c.execute(text("SELECT id, username FROM users WHERE is_admin")).one())


def _expired_token(uid: int) -> str:
    from backend import users

    raw = secrets.token_urlsafe(32)
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (:u, :h, now())"),
            {"u": uid, "h": users.token_hash(raw)},
        )
    return raw


def test_me_key_only_is_admin(authed):
    _, name = _admin()
    r = authed.get("/auth/me")
    assert r.status_code == 200, r.text
    body = r.json()
    # done depends on what the admin owned when migration 030 first ran on this test database
    assert set(body.pop("setup")) == {"step", "skipped", "deferred", "done"}
    assert body == {"username": name, "display_name": None, "is_admin": True, "preferences": {}}


def test_me_with_sessions(authed, user_session, make_user):
    from backend import users

    _, admin_name = _admin()
    assert authed.get("/auth/me", headers=user_session).json()["username"] == admin_name
    uid, name = make_user()
    tok, _ = users.create_session(uid, False)
    r = authed.get("/auth/me", headers={"X-Monai-Session": tok})
    assert r.json() == {"username": name, "display_name": None, "is_admin": False, "preferences": {},
                        "setup": {"step": None, "skipped": [], "deferred": False, "done": False}}


def test_me_bad_sessions_are_401_never_admin(authed, make_user):
    from backend import users

    uid, _ = make_user()
    iuid, _ = make_user(active=False)
    itok, _ = users.create_session(iuid, False)
    for tok in ["", "x" * 43, _expired_token(uid), itok]:
        r = authed.get("/auth/me", headers={"X-Monai-Session": tok})
        assert r.status_code == 401 and r.json() == _BAD, tok


def test_user_header_is_refused(authed, user_session):
    assert authed.get("/auth/me", headers={"X-Monai-User": "999"}).status_code == 401
    assert authed.get("/auth/me", headers={**user_session, "X-Monai-User": "999"}).status_code == 401


def test_me_requires_key(client, api_key):
    assert client.get("/auth/me").status_code == 401


def test_logout(authed, make_user):
    from backend import users

    uid, _ = make_user()
    tok, _ = users.create_session(uid, False)
    h = {"X-Monai-Session": tok}
    assert authed.post("/auth/logout", headers=h).status_code == 204
    assert authed.get("/auth/me", headers=h).status_code == 401
    assert authed.post("/auth/logout").status_code == 204


def _probe() -> FastAPI:
    from backend import auth, scope

    app = FastAPI()
    cu = [Depends(auth.current_user)]

    @app.get("/sync", dependencies=cu)
    def sync():
        return {"id": scope.current_user_id()}

    @app.get("/async", dependencies=cu)
    async def async_():
        return {"id": scope.current_user_id()}

    @app.get("/to_thread", dependencies=cu)
    async def to_thread():
        return {"id": await asyncio.to_thread(scope.current_user_id)}

    @app.get("/anyio", dependencies=cu)
    async def anyio_():
        return {"id": await anyio.to_thread.run_sync(scope.current_user_id)}

    @app.get("/none")
    def none():
        return {"id": scope.CURRENT_USER_ID.get()}

    @app.get("/who")
    def who(p=Depends(auth.current_user)):
        return {"id": p.user_id, "is_admin": p.is_admin}

    @app.get("/admin", dependencies=[Depends(auth.require_admin)])
    def admin():
        return {"ok": True}

    return app


def test_approver_key_alone_is_admin(approver_key):
    from backend import auth

    c = TestClient(_probe())
    r = c.get("/who", headers={auth._APPROVER_HEADER.model.name: approver_key})
    assert r.status_code == 200 and r.json() == {"id": _admin()[0], "is_admin": True}


def test_require_admin(authed, user_session, make_user, api_key):
    from backend import users

    c = TestClient(_probe(), headers={"MONAI_API_KEY": api_key})
    uid, _ = make_user()
    tok, _ = users.create_session(uid, False)
    assert c.get("/admin", headers={"X-Monai-Session": tok}).status_code == 403
    assert c.get("/admin", headers=user_session).status_code == 200


def test_contextvar_reaches_every_execution_context(user_session, api_key):
    c = TestClient(_probe(), headers={"MONAI_API_KEY": api_key, **user_session})
    aid = _admin()[0]
    for path in ["/sync", "/async", "/to_thread", "/anyio"]:
        assert c.get(path).json() == {"id": aid}, path
    # a later request without current_user starts from the default
    assert c.get("/none").json() == {"id": None}


def test_concurrent_requests_each_see_their_own_id(user_session, make_user, api_key):
    from backend import users

    uid, _ = make_user()
    tok, _ = users.create_session(uid, False)
    app = _probe()
    seen: dict[int, set] = {}

    def run(expected: int, headers: dict):
        c = TestClient(app, headers={"MONAI_API_KEY": api_key, **headers})
        got = seen.setdefault(expected, set())
        for i in range(20):
            got.add(c.get("/sync" if i % 2 else "/async").json()["id"])

    ts = [
        threading.Thread(target=run, args=(_admin()[0], user_session)),
        threading.Thread(target=run, args=(uid, {"X-Monai-Session": tok})),
    ]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert seen == {_admin()[0]: {_admin()[0]}, uid: {uid}}


def test_current_user_id_raises_without_user():
    from backend import scope

    with pytest.raises(RuntimeError):
        scope.current_user_id()
