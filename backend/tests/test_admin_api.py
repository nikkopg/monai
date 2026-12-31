"""
Phase 51 admin-console cases (D-01, D-02 as corrected by research finding 1), written red before any code.

Synthetic data only: users are `zz51e<hex>_*` (E, an active person with a password, a session, a share
and a reset link), `zz51x<hex>_*` (X, deactivated, one session, one share) and `zz51n<hex>_*` (people
made by invite redeem), where <hex> belongs to one `admin_world` fixture. The admin is the bootstrapped
row reached through `users.admin_user_id()`; A-D of the leak world stay non-admin and untouched, and B's
sessions are never ended because `leak_world` is module-scoped. Dates are 1995 or relative to now().

audit_log rows persist in monai_test after teardown, so activity assertions filter by the run's own
names and start time and never count totals.

Which plan turns which group green: 51-04 owns the invite, preferences and last sign-in cases;
51-05 owns the users list, reset links, deactivate, activity and inactive-member cases. The cases
may be fixed for a test bug but never dropped or weakened.
"""

import inspect
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.db import engine
from backend.tests.leak_fixture import World, leak_world  # noqa: F401  (fixture)
from backend.tests.test_auth import _api_routes
from backend.tests.test_users import make_user  # noqa: F401  (fixture)

USERNAME_RULE = "Use 3 to 32 letters, numbers, dots, dashes or underscores."
USERNAME_TAKEN = "That username is taken. Choose another."
DISPLAY_RULE = "Use 64 characters or fewer, with no tabs or line breaks."
ADMIN_DEACTIVATE = "The admin can't be deactivated"
ADMIN_STATUS = "The admin's status can't be changed"
ADMIN_RESET = "Change the admin's password in the Password card"
MISSING_ID = 2_000_000_000
TOKEN_RE = r"[A-Za-z0-9_-]{43}"


def inactive_reset(name: str) -> str:
    return f"Reactivate {name} before making a reset link"


# Invite rows made by SQL inside a test body (their created_at is in the past, so teardown cannot
# find them by start time); the fixture deletes these ids as well.
_INVITE_IDS: list[int] = []


@dataclass(frozen=True)
class AdminWorld:
    w: World
    hx: str
    started: datetime
    admin_id: int
    admin_headers: dict
    e_id: int
    e_name: str
    e_password: str
    e_headers: dict
    e_reset_token: str
    x_id: int
    x_name: str


@pytest.fixture()
def admin_world(leak_world, make_user):  # noqa: F811
    """One admin session, an active user E and a deactivated user X on the leak world's shared account.

    Function-scoped: every case may change E, X and the invites. Teardown runs even when a case fails.
    """
    from backend import users

    hx = secrets.token_hex(3)
    with engine.connect() as c:
        started = c.execute(text("SELECT now()")).scalar_one()
    admin_id = users.admin_user_id()
    admin_raw, _ = users.create_session(admin_id, False)
    try:
        shared = leak_world.accts["shared"].id
        e_pw = secrets.token_urlsafe(12)
        e_id, e_name, _ = make_user(f"zz51e{hx}", password=e_pw)
        e_raw, _ = users.create_session(e_id, False)
        x_id, x_name, _ = make_user(f"zz51x{hx}", active=False)
        users.create_session(x_id, False)
        with engine.begin() as c:
            for uid in (e_id, x_id):
                c.execute(
                    text("INSERT INTO account_members (account_id, user_id) VALUES (:a, :u)"),
                    {"a": shared, "u": uid},
                )
        issued = users.issue_reset_token(e_name)
        assert issued is not None
        yield AdminWorld(
            w=leak_world, hx=hx, started=started, admin_id=admin_id,
            admin_headers={"X-Monai-Session": admin_raw}, e_id=e_id, e_name=e_name, e_password=e_pw,
            e_headers={"X-Monai-Session": e_raw}, e_reset_token=issued[0], x_id=x_id, x_name=x_name,
        )
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM users WHERE username ~ :re"), {"re": f"^zz51[exn]{hx}"})  # sessions, tokens, shares cascade
            c.execute(
                text("DELETE FROM user_tokens WHERE kind = 'invite' AND user_id IS NULL "
                     "AND (created_at >= :s OR id = ANY(:ids))"),
                {"s": started, "ids": list(_INVITE_IDS)},
            )
            c.execute(text("DELETE FROM sessions WHERE token_hash = :h"), {"h": users.token_hash(admin_raw)})
        _INVITE_IDS.clear()


@pytest.fixture(autouse=True)
def _clear_fails():
    from backend import users

    users._FAILS.clear()
    yield
    users._FAILS.clear()


def post_invite(authed, aw: AdminWorld):
    return authed.post("/admin/invites", headers=aw.admin_headers)


def redeem(authed, token: str, username: str, password: str, display_name: str | None = None, **extra):
    body = {"token": token, "username": username, "display_name": display_name, "password": password, **extra}
    return authed.post("/auth/invite", json=body)


def check(authed, token: str) -> str:
    r = authed.post("/auth/invite/check", json={"token": token})
    assert r.status_code == 200, r.text
    return r.json()["state"]


def me(authed, headers: dict) -> dict:
    r = authed.get("/auth/me", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_invite_end_to_end(authed, admin_world):
    aw = admin_world
    r = post_invite(authed, aw)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert re.fullmatch(TOKEN_RE, token)

    name, password = f"zz51n{aw.hx}_1", secrets.token_urlsafe(9)
    assert len(password) == 12
    r = redeem(authed, token, name, password, "Zz51 Newcomer")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    session = r.json()["token"]
    assert re.fullmatch(TOKEN_RE, session)
    who = me(authed, {"X-Monai-Session": session})
    assert who["username"] == name and who["display_name"] == "Zz51 Newcomer" and who["is_admin"] is False

    again = redeem(authed, token, f"zz51n{aw.hx}_2", secrets.token_urlsafe(9))
    assert again.status_code == 400 and again.json() == {"state": "used"}


# ---- helpers for the invite, preference and guard cases ----


def scalar(sql: str, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def uname(uid: int) -> str:
    return scalar("SELECT username FROM users WHERE id = :i", i=uid)


def new_invite(authed, aw: AdminWorld) -> tuple[int, str]:
    r = post_invite(authed, aw)
    assert r.status_code == 200, r.text
    return r.json()["id"], r.json()["token"]


def invite_row(raw: str, state: str) -> int:
    """An invite in state 'pending', 'used' or 'expired', made by SQL. Needs migration 029 (no user yet)."""
    from backend import users

    with engine.begin() as c:
        rid = c.execute(
            text("INSERT INTO user_tokens (kind, token_hash, created_at, expires_at, used_at) "
                 "VALUES ('invite', :h, now() - interval '1 hour', "
                 "CASE WHEN CAST(:exp AS boolean) THEN now() - interval '1 second' "
                 "ELSE now() + interval '72 hours' END, "
                 "CASE WHEN CAST(:used AS boolean) THEN now() ELSE NULL END) RETURNING id"),
            {"h": users.token_hash(raw), "exp": state == "expired", "used": state == "used"},
        ).scalar_one()
    _INVITE_IDS.append(rid)
    return rid


def put_prefs(authed, headers: dict, body: dict):
    return authed.put("/me/preferences", headers=headers, json=body)


# ---- ADMIN-02, ADMIN-03, ADMIN-04: invites ----


def test_invite_create_shown_once(authed, admin_world):
    from backend import users

    aw = admin_world
    r = post_invite(authed, aw)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"id", "token", "created_at", "expires_at"}
    token = body["token"]
    row = scalar_row("SELECT kind, user_id, used_at, token_hash, expires_at - created_at = interval '72 hours' AS span "
                     "FROM user_tokens WHERE id = :i", i=body["id"])
    assert row.kind == "invite" and row.user_id is None and row.used_at is None
    assert row.token_hash == users.token_hash(token) and row.token_hash != token
    assert row.span is True
    with engine.connect() as c:
        audit = c.execute(
            text("SELECT user_id, after::text AS after FROM audit_log "
                 "WHERE entity = 'user_invite' AND operation = 'create' AND entity_id = :i"),
            {"i": body["id"]},
        ).all()
    assert len(audit) == 1 and audit[0].user_id == aw.admin_id
    assert token not in (audit[0].after or "") and row.token_hash not in (audit[0].after or "")


def scalar_row(sql: str, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).one()


def test_invite_check_states(authed, admin_world):
    aw = admin_world
    invite_id, token = new_invite(authed, aw)
    assert check(authed, token) == "ok"
    assert check(authed, secrets.token_urlsafe(32)) == "invalid"
    assert check(authed, "") == "invalid"
    used, expired = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    invite_row(used, "used")
    invite_row(expired, "expired")
    assert check(authed, used) == "used"
    assert check(authed, expired) == "expired"
    assert authed.delete(f"/admin/invites/{invite_id}", headers=aw.admin_headers).status_code == 204
    assert check(authed, token) == "invalid"


def test_invite_redeem_refusals_keep_invite(authed, admin_world):
    aw = admin_world
    _, token = new_invite(authed, aw)
    ok_name, pw = f"zz51n{aw.hx}_9", secrets.token_urlsafe(12)
    bad_names = ["", "ab", "zz51 space", "x" * 33, "x" * 65, "x" * 1024]
    for n in bad_names:
        r = redeem(authed, token, n, pw)
        assert r.status_code == 422 and r.json()["detail"] == USERNAME_RULE, (n, r.text)
    r = redeem(authed, token, uname(aw.w.uid["B"]).upper(), pw)
    assert r.status_code == 422 and r.json()["detail"] == USERNAME_TAKEN, r.text
    for display in ("x" * 65, "x" * 257, "x" * 1024, "has\ttab", "has\nbreak"):
        r = redeem(authed, token, ok_name, pw, display)
        assert r.status_code == 422 and r.json()["detail"] == DISPLAY_RULE, (display, r.text)
    for bad_pw, detail in (("", "Use at least 10 characters."), ("x" * 9, "Use at least 10 characters."),
                           ("x" * 257, "Use 256 characters or fewer.")):
        r = redeem(authed, token, ok_name, bad_pw)
        assert r.status_code == 422 and r.json()["detail"] == detail, (len(bad_pw), r.text)
    assert check(authed, token) == "ok"
    tried = [n.lower() for n in bad_names if n] + [ok_name]
    assert scalar("SELECT count(*) FROM users WHERE lower(username) = ANY(:n)", n=tried) == 0
    assert redeem(authed, token, ok_name, pw, "").status_code == 200  # an empty display name is allowed
    assert scalar("SELECT display_name FROM users WHERE username = :n", n=ok_name) is None


def test_invite_redeem_one_winner(authed, admin_world):
    aw = admin_world
    _, token = new_invite(authed, aw)
    names = [f"zz51n{aw.hx}_{i}" for i in (3, 4)]
    barrier = threading.Barrier(2)
    results: list[tuple[int, dict]] = []

    def go(name):
        barrier.wait()
        r = redeem(authed, token, name, secrets.token_urlsafe(12))
        results.append((r.status_code, r.json()))

    threads = [threading.Thread(target=go, args=(n,)) for n in names]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(s for s, _ in results) == [200, 400]
    assert [b for s, b in results if s == 400] == [{"state": "used"}]
    assert scalar("SELECT count(*) FROM users WHERE username = ANY(:n)", n=names) == 1


def test_invite_never_makes_admin(authed, admin_world):
    aw = admin_world
    _, token = new_invite(authed, aw)
    name = f"zz51n{aw.hx}_5"
    r = redeem(authed, token, name, secrets.token_urlsafe(12), is_admin=True)
    assert r.status_code == 200, r.text
    assert scalar("SELECT is_admin FROM users WHERE username = :n", n=name) is False
    assert scalar("SELECT count(*) FROM users WHERE is_admin") == 1


def test_invite_list_and_revoke(authed, admin_world):
    aw = admin_world
    first_id, first_token = new_invite(authed, aw)
    second_id, _ = new_invite(authed, aw)
    used_id, expired_id = invite_row(secrets.token_urlsafe(32), "used"), invite_row(secrets.token_urlsafe(32), "expired")
    r = authed.get("/admin/invites", headers=aw.admin_headers)
    assert r.status_code == 200, r.text
    items = r.json()
    assert all(set(i) == {"id", "created_at", "expires_at"} for i in items)
    ids = [i["id"] for i in items]
    assert ids.index(second_id) < ids.index(first_id)
    assert used_id not in ids and expired_id not in ids
    stamps = [i["created_at"] for i in items]
    assert stamps == sorted(stamps, reverse=True)

    assert authed.delete(f"/admin/invites/{first_id}", headers=aw.admin_headers).status_code == 204
    assert check(authed, first_token) == "invalid"
    assert scalar("SELECT count(*) FROM audit_log WHERE entity = 'user_invite' AND operation = 'delete' "
                  "AND entity_id = :i", i=first_id) == 1
    for gone in (used_id, expired_id, MISSING_ID):
        assert authed.delete(f"/admin/invites/{gone}", headers=aw.admin_headers).status_code == 404, gone


def test_only_invite_redeem_creates_users():
    from backend import users

    assert hasattr(users, "redeem_invite")
    pattern = re.compile(r"INSERT\s+INTO\s+users\b", re.I)
    assert len(pattern.findall(inspect.getsource(users.redeem_invite))) == 1
    total = sum(len(pattern.findall(p.read_text())) for p in Path(users.__file__).parent.glob("*.py"))
    assert total == 1, "a user may only be created by users.redeem_invite"


# ---- SET-02: per-user preferences ----


def test_preferences_follow_the_user(authed, admin_world):
    from backend import users

    aw = admin_world
    assert me(authed, aw.e_headers)["preferences"] == {}
    r = put_prefs(authed, aw.e_headers, {"hide_amounts": True})
    assert r.status_code == 200 and r.json() == {"preferences": {"hide_amounts": True}}, r.text
    second = {"X-Monai-Session": users.create_session(aw.e_id, False)[0]}
    assert me(authed, second)["preferences"] == {"hide_amounts": True}
    assert "hide_amounts" not in me(authed, aw.w.headers["B"])["preferences"]
    assert put_prefs(authed, aw.e_headers, {"hide_amounts": False}).status_code == 200
    assert put_prefs(authed, aw.e_headers, {"hide_amounts": True}).status_code == 200
    assert me(authed, aw.e_headers)["preferences"] == {"hide_amounts": True}
    r = put_prefs(authed, aw.e_headers, {})
    assert r.status_code == 200 and r.json() == {"preferences": {"hide_amounts": True}}
    for bad in ({"theme": "dark"}, {"hide_amounts": "yes"}):
        assert put_prefs(authed, aw.e_headers, bad).status_code == 422, bad
    assert me(authed, aw.e_headers)["preferences"] == {"hide_amounts": True}


# ---- ADMIN-01 and ADMIN-07 data: last sign-in ----


def test_last_login_recorded(authed, admin_world, make_user):  # noqa: F811
    from backend import users

    aw = admin_world
    uid, name, pw = make_user(f"zz51n{aw.hx}")

    def last_login(i: int):
        return scalar("SELECT last_login_at FROM users WHERE id = :i", i=i)

    assert last_login(uid) is None
    r = authed.post("/auth/login", json={"username": name, "password": pw, "client_ip": "203.0.113.51"})
    assert r.status_code == 200, r.text
    assert scalar("SELECT last_login_at > now() - interval '1 minute' FROM users WHERE id = :i", i=uid) is True

    _, token = new_invite(authed, aw)
    joined = f"zz51n{aw.hx}_6"
    assert redeem(authed, token, joined, secrets.token_urlsafe(12)).status_code == 200
    assert scalar("SELECT last_login_at FROM users WHERE username = :n", n=joined) is not None

    before = last_login(uid)
    reset_token = users.issue_reset_token(name)[0]
    r = authed.post("/auth/reset", json={"token": reset_token, "new_password": secrets.token_urlsafe(12)})
    assert r.status_code == 200, r.text
    assert last_login(uid) > before


# ---- guards that hold today and must keep holding ----


def _models(ann, seen=None):
    """Every pydantic model reachable from an annotation, through Optional, list and dict."""
    import typing

    from pydantic import BaseModel

    seen = set() if seen is None else seen
    if inspect.isclass(ann) and issubclass(ann, BaseModel) and ann not in seen:
        seen.add(ann)
        yield ann
        for f in ann.model_fields.values():
            yield from _models(f.annotation, seen)
    for a in typing.get_args(ann):
        yield from _models(a, seen)


def test_guard_no_body_field_reaches_is_admin():
    from backend.main import app

    names, models = [], 0
    for r, _ in _api_routes(app.routes):
        for p in r.dependant.body_params:
            names += [p.name, getattr(p, "alias", None)]
            for m in _models(p.field_info.annotation):
                models += 1
                for key, f in m.model_fields.items():
                    names += [key, f.alias]
    assert models > 10, "the walker found no request body models"
    assert "is_admin" not in names


def test_guard_no_user_delete_route():
    from backend.main import app

    bad = [(r.path, sorted(r.methods)) for r, _ in _api_routes(app.routes)
           if "DELETE" in r.methods and r.path.startswith(("/admin/users", "/users"))]
    assert not bad, f"users are deactivated, never deleted: {bad}"


# ---- ADMIN-01, ADMIN-05..08: users, reset links, deactivation, activity ----


def admin_post(authed, aw: AdminWorld, path: str):
    return authed.post(path, headers=aw.admin_headers)


def login(authed, name: str, password: str):
    return authed.post("/auth/login", json={"username": name, "password": password, "client_ip": "203.0.113.52"})


def reset_state(authed, token: str) -> str:
    return authed.post("/auth/reset/check", json={"token": token}).json()["state"]


def audit_count(entity: str, operation: str, entity_id: int) -> int:
    return scalar("SELECT count(*) FROM audit_log WHERE entity = :e AND operation = :o AND entity_id = :i",
                  e=entity, o=operation, i=entity_id)


def test_users_list_has_no_money(authed, admin_world):
    aw = admin_world
    r = authed.get("/admin/users", headers=aw.admin_headers)
    assert r.status_code == 200, r.text
    items = r.json()
    keys = {"id", "username", "display_name", "is_admin", "is_active", "created_at", "last_login_at"}
    assert all(set(i) == keys for i in items)
    assert items[0]["id"] == aw.admin_id and items[0]["is_admin"] is True
    by_id = {i["id"]: i for i in items}
    assert by_id[aw.e_id]["username"] == aw.e_name and by_id[aw.e_id]["is_active"] is True
    assert by_id[aw.e_id]["last_login_at"] is not None
    assert by_id[aw.x_id]["is_active"] is False
    assert not [a.name for a in aw.w.accts.values() if a.name in r.text]


def test_reset_link_shown_once_and_replaces(authed, admin_world):
    from backend import users

    aw = admin_world
    assert reset_state(authed, aw.e_reset_token) == "ok"
    r = admin_post(authed, aw, f"/admin/users/{aw.e_id}/reset-link")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"token", "expires_at", "username"} and body["username"] == aw.e_name
    token = body["token"]
    assert scalar("SELECT expires_at - created_at = interval '24 hours' FROM user_tokens "
                  "WHERE token_hash = :h AND kind = 'reset'", h=users.token_hash(token)) is True
    assert reset_state(authed, aw.e_reset_token) == "invalid"
    r = authed.post("/auth/reset", json={"token": token, "new_password": secrets.token_urlsafe(12)})
    assert r.status_code == 200, r.text
    assert authed.get("/auth/me", headers=aw.e_headers).status_code == 401
    with engine.connect() as c:
        rows = {(r.operation, r.user_id) for r in c.execute(
            text("SELECT operation, user_id FROM audit_log WHERE entity = 'user_reset' AND after->>'username' = :n"),
            {"n": aw.e_name})}
    assert ("create", aw.admin_id) in rows and ("redeem", aw.e_id) in rows


def test_reset_link_refusals(authed, admin_world):
    aw = admin_world
    sql = "SELECT count(*) FROM user_tokens WHERE kind = 'reset' AND user_id = ANY(:u)"
    before = scalar(sql, u=[aw.admin_id, aw.x_id])
    for uid, detail in ((aw.admin_id, ADMIN_RESET), (aw.x_id, inactive_reset(aw.x_name))):
        r = admin_post(authed, aw, f"/admin/users/{uid}/reset-link")
        assert r.status_code == 422 and r.json()["detail"] == detail, (uid, r.text)
    assert admin_post(authed, aw, f"/admin/users/{MISSING_ID}/reset-link").status_code == 404
    assert scalar(sql, u=[aw.admin_id, aw.x_id]) == before


def test_reset_link_dead_while_deactivated(authed, admin_world):
    from backend import users

    aw = admin_world
    token = users.issue_reset_token(aw.x_name)[0]  # the CLI path has no active check
    sessions = "SELECT array_agg(id ORDER BY id) FROM sessions WHERE user_id = :u"
    row = "SELECT password_hash, last_login_at FROM users WHERE id = :u"
    before_user, before_sessions = scalar_row(row, u=aw.x_id), scalar(sessions, u=aw.x_id)
    before_audit = audit_count("user_reset", "redeem", aw.x_id)
    assert before_sessions

    r = authed.post("/auth/reset/check", json={"token": token})
    assert r.json() == {"state": "invalid", "username": None}, r.text
    r = authed.post("/auth/reset", json={"token": token, "new_password": secrets.token_urlsafe(12)})
    assert r.status_code == 400 and r.json() == {"state": "invalid"}, r.text
    assert scalar_row(row, u=aw.x_id) == before_user
    assert scalar(sessions, u=aw.x_id) == before_sessions
    assert audit_count("user_reset", "redeem", aw.x_id) == before_audit
    assert scalar("SELECT used_at FROM user_tokens WHERE token_hash = :h", h=users.token_hash(token)) is None

    assert admin_post(authed, aw, f"/admin/users/{aw.x_id}/reactivate").status_code == 200
    assert scalar(sessions, u=aw.x_id) == before_sessions


def test_deactivate_keeps_data_and_ends_sessions(authed, admin_world, make_user):  # noqa: F811
    aw = admin_world
    shared = aw.w.accts["shared"].id
    directory = lambda: [u["username"] for u in authed.get("/users/directory", headers=aw.w.headers["A"]).json()]  # noqa: E731
    assert aw.e_name in directory()
    assert authed.get("/auth/me", headers=aw.e_headers).status_code == 200

    r = admin_post(authed, aw, f"/admin/users/{aw.e_id}/deactivate")
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False
    assert authed.get("/auth/me", headers=aw.e_headers).status_code == 401
    real, wrong = login(authed, aw.e_name, aw.e_password), login(authed, aw.e_name, "wrong-" + secrets.token_hex(4))
    assert real.status_code == 401 == wrong.status_code
    assert real.json()["detail"] == wrong.json()["detail"]
    assert scalar("SELECT count(*) FROM user_tokens WHERE user_id = :u AND kind = 'reset' AND used_at IS NULL",
                  u=aw.e_id) == 0
    assert scalar("SELECT count(*) FROM account_members WHERE user_id = :u AND account_id = :a",
                  u=aw.e_id, a=shared) == 1
    assert scalar("SELECT count(*) FROM users WHERE id = :u", u=aw.e_id) == 1
    assert aw.e_name not in directory()
    assert audit_count("user", "deactivate", aw.e_id) == 1
    with engine.connect() as c:
        actor = c.execute(text("SELECT user_id FROM audit_log WHERE entity = 'user' AND operation = 'deactivate' "
                               "AND entity_id = :i"), {"i": aw.e_id}).scalar_one()
    assert actor == aw.admin_id

    assert admin_post(authed, aw, f"/admin/users/{aw.e_id}/deactivate").status_code == 200
    assert audit_count("user", "deactivate", aw.e_id) == 1  # idempotent: no second row

    fresh_id, _, _ = make_user(f"zz51n{aw.hx}")  # no sessions at all
    assert admin_post(authed, aw, f"/admin/users/{fresh_id}/deactivate").status_code == 200


def test_reactivate_restores_sign_in(authed, admin_world):
    aw = admin_world
    assert admin_post(authed, aw, f"/admin/users/{aw.e_id}/deactivate").status_code == 200
    r = admin_post(authed, aw, f"/admin/users/{aw.e_id}/reactivate")
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is True
    assert authed.get("/auth/me", headers=aw.e_headers).status_code == 401  # the old session stays ended
    assert login(authed, aw.e_name, aw.e_password).status_code == 200
    assert audit_count("user", "reactivate", aw.e_id) == 1
    assert admin_post(authed, aw, f"/admin/users/{aw.e_id}/reactivate").status_code == 200
    assert audit_count("user", "reactivate", aw.e_id) == 1


def test_inactive_member_marked(authed, admin_world):
    aw = admin_world
    shared = aw.w.accts["shared"].id
    a = aw.w.headers["A"]
    r = authed.get("/accounts", headers=a)
    assert r.status_code == 200, r.text
    acct = next(x for x in r.json() if x["id"] == shared)
    assert aw.x_name in acct["member_usernames"]
    assert acct["inactive_member_usernames"] == [aw.x_name]
    r = authed.get(f"/accounts/{shared}/members", headers=a)
    assert r.status_code == 200, r.text
    members = r.json()["members"]
    assert {m["username"] for m in members} >= {aw.x_name, aw.e_name}
    assert all(m["is_active"] is (m["username"] != aw.x_name) for m in members), members


def test_inactive_member_can_be_removed(authed, admin_world):
    aw = admin_world
    shared = aw.w.accts["shared"].id
    a = aw.w.headers["A"]

    def preview(user_id: int, action: str):
        return authed.get(f"/accounts/{shared}/members/preview", headers=a,
                          params={"user_id": user_id, "action": action})

    r = preview(aw.x_id, "remove")
    assert r.status_code == 200, r.text
    body = r.json()
    assert float(body["net_worth_change_idr"]) == -float(body["balance_idr"])
    for user_id, action in ((aw.x_id, "add"), (MISSING_ID, "remove")):
        r = preview(user_id, action)
        assert r.status_code == 422 and r.json()["detail"] == "That person can't be found", (action, r.text)
    r = authed.delete(f"/accounts/{shared}/members/{aw.x_id}", headers=a)
    assert r.status_code == 200, r.text
    assert aw.x_name not in [m["username"] for m in r.json()["members"]]
    assert scalar("SELECT count(*) FROM account_members WHERE account_id = :a AND user_id = :u",
                  a=shared, u=aw.x_id) == 0


def test_admin_cannot_be_deactivated(authed, admin_world):
    aw = admin_world
    r = admin_post(authed, aw, f"/admin/users/{aw.admin_id}/deactivate")
    assert r.status_code == 422 and r.json()["detail"] == ADMIN_DEACTIVATE, r.text
    r = admin_post(authed, aw, f"/admin/users/{aw.admin_id}/reactivate")
    assert r.status_code == 422 and r.json()["detail"] == ADMIN_STATUS, r.text
    row = scalar_row("SELECT is_admin, is_active FROM users WHERE id = :i", i=aw.admin_id)
    assert row.is_admin is True and row.is_active is True
    assert scalar("SELECT count(*) FROM users WHERE is_admin") == 1


def test_activity_names_people_not_accounts(authed, admin_world):
    from backend import users

    aw = admin_world
    w, h = aw.w, aw.admin_headers
    shared = w.accts["shared"].id
    admin, a_name, new_name = uname(aw.admin_id), uname(w.uid["A"]), f"zz51n{aw.hx}_7"

    first_id, first_token = new_invite(authed, aw)
    assert authed.delete(f"/admin/invites/{first_id}", headers=h).status_code == 204
    second_id, second_token = new_invite(authed, aw)
    assert redeem(authed, second_token, new_name, secrets.token_urlsafe(12)).status_code == 200
    r = admin_post(authed, aw, f"/admin/users/{aw.e_id}/reset-link")
    assert r.status_code == 200, r.text
    reset_token = r.json()["token"]
    r = authed.post("/auth/reset", json={"token": reset_token, "new_password": secrets.token_urlsafe(12)})
    assert r.status_code == 200, r.text
    e_headers = {"X-Monai-Session": r.json()["token"]}  # the reset ended E's earlier session
    assert admin_post(authed, aw, f"/admin/users/{aw.x_id}/reactivate").status_code == 200
    assert admin_post(authed, aw, f"/admin/users/{aw.x_id}/deactivate").status_code == 200
    assert authed.delete(f"/accounts/{shared}/members/{aw.e_id}", headers=w.headers["A"]).status_code == 200
    r = authed.post(f"/accounts/{shared}/members", headers=w.headers["A"], json={"user_id": aw.e_id})
    assert r.status_code == 201, r.text
    assert authed.delete(f"/accounts/{shared}/members/{aw.e_id}", headers=e_headers).status_code == 200

    r = authed.get("/admin/activity", headers=h)
    assert r.status_code == 200, r.text
    items = r.json()
    assert 0 < len(items) <= 100 and all(set(i) == {"at", "sentence"} for i in items)

    def when(i):
        at = datetime.fromisoformat(i["at"])
        return at if at.tzinfo else at.replace(tzinfo=timezone.utc)

    ats = [when(i) for i in items]
    assert ats == sorted(ats, reverse=True)
    mine = iter([i["sentence"] for i in reversed(items) if when(i) >= aw.started])  # oldest first
    expected = [
        f"{admin} made an invite link", f"{admin} revoked an invite link",
        f"{new_name} joined with an invite link", f"{admin} made a reset link for {aw.e_name}",
        f"{aw.e_name} set a new password with a reset link", f"{admin} reactivated {aw.x_name}",
        f"{admin} deactivated {aw.x_name}", f"{a_name} stopped sharing an account with {aw.e_name}",
        f"{a_name} shared an account with {aw.e_name}", f"{aw.e_name} left a shared account",
    ]
    missing = next((s for s in expected if s not in mine), None)
    assert missing is None, f"not found, in order of occurrence: {missing!r}"
    assert not [a.name for a in w.accts.values() if a.name in r.text]

    secrets_seen = [first_token, second_token, aw.e_reset_token, reset_token]
    secrets_seen += [users.token_hash(t) for t in secrets_seen]
    with engine.connect() as c:
        blobs = list(c.execute(
            text("SELECT after::text FROM audit_log WHERE created_at >= :s AND entity IN ('user_invite', 'user_reset', 'user') "
                 "AND (after->>'username' = ANY(:n) OR (entity = 'user_invite' AND entity_id = ANY(:i)))"),
            {"s": aw.started, "n": [aw.e_name, aw.x_name, new_name], "i": [first_id, second_id]}).scalars())
    assert blobs, "the run wrote no audit rows to check"
    assert not [s for s in secrets_seen for b in blobs if s in (b or "")]


def test_activity_cli_reset_has_no_actor(authed, admin_world, capsys):
    from backend import users

    aw = admin_world
    sql = ("SELECT count(*) FROM audit_log WHERE entity = 'user_reset' AND operation = 'create' "
           "AND user_id IS NULL AND after->>'username' = :n")
    before = scalar(sql, n=aw.e_name)
    capsys.readouterr()
    assert users.main(["reset-link", aw.e_name]) == 0
    capsys.readouterr()
    assert scalar(sql, n=aw.e_name) == before + 1
    r = authed.get("/admin/activity", headers=aw.admin_headers)
    assert r.status_code == 200, r.text
    assert f"A reset link was made for {aw.e_name}" in [i["sentence"] for i in r.json()]
