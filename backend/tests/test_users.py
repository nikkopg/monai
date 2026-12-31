"""
Phase 46 sign-in: POST /auth/login, scrypt hashing, sessions and principal lookup.

Synthetic data only: users are `alex_<hex>` / `sam_<hex>` with generated passwords,
created by SQL on the monai_test database and deleted in teardown (sessions go with
them through ON DELETE CASCADE). The admin row comes from migration 025 and is only
ever looked up by is_admin, never by name.
"""

import base64
import hashlib
import os
import re
import secrets
import threading
import time

import pytest
from sqlalchemy import text

from backend.db import engine

_TOKEN_RE = r"^[A-Za-z0-9_-]{43}$"
_SLOW_BODY = {"detail": "Invalid username or password", "slowed": False}


def _hash(pw: str) -> str:
    """Documented format, built here with hashlib so the tracer does not lean on backend.users."""
    salt = os.urandom(16)
    d = hashlib.scrypt(pw.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=2**28, dklen=32)
    return f"scrypt$17$8$1${base64.b64encode(salt).decode()}${base64.b64encode(d).decode()}"


@pytest.fixture()
def make_user():
    ids: list[int] = []

    def _make(prefix: str = "alex", *, password: str | None = None, active: bool = True, with_hash: bool = True):
        name = f"{prefix}_{secrets.token_hex(3)}"
        pw = password if password is not None else secrets.token_urlsafe(12)
        with engine.begin() as c:
            uid = c.execute(
                text("INSERT INTO users (username, password_hash, is_active) VALUES (:u, :h, :a) RETURNING id"),
                {"u": name, "h": _hash(pw) if with_hash else None, "a": active},
            ).scalar_one()
        ids.append(uid)
        return uid, name, pw

    yield _make
    with engine.begin() as c:
        for uid in ids:
            c.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid})


def _login(c, username, password, remember=False, ip=None):
    body = {"username": username, "password": password, "remember": remember}
    if ip is not None:
        body["client_ip"] = ip
    return c.post("/auth/login", json=body)


@pytest.fixture(autouse=True)
def _clear_fails():
    from backend import users

    users._FAILS.clear()
    yield
    users._FAILS.clear()


@pytest.fixture()
def sleeps(monkeypatch):
    """Replace users._sleep with a recorder so a throttled test never really waits."""
    from backend import users

    rec: list[float] = []

    async def fake(d):
        rec.append(d)

    monkeypatch.setattr(users, "_sleep", fake)
    return rec


def test_login_issues_session_tracer(authed, make_user):
    uid, name, pw = make_user()
    r = _login(authed, name.upper(), pw)
    assert r.status_code == 200, r.text
    body = r.json()
    assert re.match(_TOKEN_RE, body["token"])
    assert body["expires_at"]
    assert r.headers["cache-control"] == "no-store"
    with engine.connect() as c:
        row = c.execute(
            text("SELECT user_id FROM sessions WHERE token_hash = :h"),
            {"h": hashlib.sha256(body["token"].encode()).hexdigest()},
        ).first()
        assert row is not None and row[0] == uid
        raw_anywhere = c.execute(
            text("SELECT count(*) FROM sessions WHERE token_hash = :t"), {"t": body["token"]}
        ).scalar()
        assert raw_anywhere == 0


@pytest.mark.parametrize("remember,interval", [(False, "12 hours"), (True, "30 days")])
def test_login_session_expiry(authed, make_user, remember, interval):
    uid, name, pw = make_user()
    assert _login(authed, name, pw, remember).status_code == 200
    with engine.connect() as c:
        ok = c.execute(
            text("SELECT bool_and(expires_at - created_at = CAST(:i AS interval)) FROM sessions WHERE user_id = :u"),
            {"i": interval, "u": uid},
        ).scalar()
    assert ok is True


def test_login_new_token_every_time(authed, make_user):
    uid, name, pw = make_user()
    a = _login(authed, name, pw).json()["token"]
    b = _login(authed, name, pw).json()["token"]
    assert a != b
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM sessions WHERE user_id = :u"), {"u": uid}).scalar() == 2


def test_login_enumeration_identical(authed, make_user, monkeypatch):
    from backend import users

    _, real, pw = make_user()
    _, nohash, _ = make_user(with_hash=False)
    _, inactive, ipw = make_user(active=False)
    calls: list[int] = []
    real_scrypt = users._scrypt

    def spy(*a, **k):
        calls.append(1)
        return real_scrypt(*a, **k)

    monkeypatch.setattr(users, "_scrypt", spy)
    cases = [
        ("nobody_" + secrets.token_hex(3), pw),
        (real, pw + "x"),
        ("", pw),
        (real, ""),
        (nohash, pw),
        (inactive, ipw),
    ]
    bodies = set()
    for i, (u, p) in enumerate(cases):
        calls.clear()
        r = _login(authed, u, p, ip=f"198.51.100.{i}")
        assert r.status_code == 401, (u, r.text)
        assert r.json() == _SLOW_BODY
        assert len(calls) == 1, (u, len(calls))
        bodies.add(r.content)
    assert len(bodies) == 1


def test_login_strips_username_not_password(authed, make_user):
    _, name, pw = make_user()
    assert _login(authed, f"  {name}  ", pw).status_code == 200
    assert _login(authed, name, pw + " ").status_code == 401


def test_stored_only_hashed_format():
    from backend import users

    pw = secrets.token_urlsafe(12)
    h = users.hash_password(pw)
    assert h.startswith("scrypt$17$8$1$") and len(h.split("$")) == 6
    assert users.verify_password(pw, h) is True
    assert users.verify_password(pw + "x", h) is False
    assert users.hash_password(pw) != h


def test_scrypt_concurrency_capped_at_two(monkeypatch):
    from backend import users

    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def slow(*a, **k):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return b"\0" * 32

    monkeypatch.setattr(users.hashlib, "scrypt", slow)
    ts = [threading.Thread(target=users.verify_password, args=("pw", None)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert state["peak"] == 2


def _admin_id() -> int:
    with engine.connect() as c:
        return c.execute(text("SELECT id FROM users WHERE is_admin")).scalar_one()


def test_principal_for(make_user):
    from backend import users

    p = users.principal_for(None)
    assert p is not None and p.is_admin and p.user_id == _admin_id() and p.session_id is None

    uid, name, pw = make_user()
    token, _ = users.create_session(uid, False)
    p = users.principal_for(token)
    assert p is not None and p.user_id == uid and p.username == name and p.session_id is not None
    assert users.principal_for("") is None
    assert users.principal_for("x" * 43) is None

    exp_tok = "expired-" + secrets.token_hex(4)
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (:u, :h, now())"),
            {"u": uid, "h": users.token_hash(exp_tok)},
        )
    assert users.principal_for(exp_tok) is None

    iuid, _, _ = make_user(active=False)
    itok, _ = users.create_session(iuid, False)
    assert users.principal_for(itok) is None

    users.end_session(p.session_id)
    assert users.principal_for(token) is None


def test_login_requires_api_key(client, api_key):
    r = client.post("/auth/login", json={"username": "x", "password": "y"})
    assert r.status_code == 401


# ---- Phase 46-02: login throttle (AUTH-03) ----


def _wrong(c, name, ip="203.0.113.7"):
    return _login(c, name, "wrong-" + secrets.token_hex(3), ip=ip)


def test_throttle_sixth_failure_is_slowed_tracer(authed, make_user, sleeps):
    _, name, _ = make_user()
    for _ in range(5):
        r = _wrong(authed, name)
        assert r.status_code == 401 and r.json()["slowed"] is False
    assert sleeps == []
    r = _wrong(authed, name)
    assert r.status_code == 401 and r.json() == {"detail": "Invalid username or password", "slowed": True}
    assert sleeps == [2]


def test_throttle_delay_doubles_to_cap(authed, make_user, sleeps):
    _, name, _ = make_user()
    for _ in range(9):
        _wrong(authed, name)
    assert sleeps == [2, 4, 8, 8]


def test_throttle_never_locks_and_right_password_waits(authed, make_user, sleeps):
    _, name, pw = make_user()
    for _ in range(7):
        _wrong(authed, name)
    sleeps.clear()
    r = _login(authed, name, pw, ip="203.0.113.7")
    assert r.status_code == 200 and sleeps == [8]
    for _ in range(20):
        _wrong(authed, name)
    assert _login(authed, name, pw, ip="203.0.113.7").status_code == 200


def test_throttle_per_address(authed, make_user, sleeps):
    names = [make_user()[1] for _ in range(6)]
    results = [_wrong(authed, n, ip="203.0.113.9") for n in names]
    assert [r.json()["slowed"] for r in results] == [False] * 5 + [True]
    assert sleeps == [2]


def test_throttle_unknown_username_identical(authed, make_user, sleeps):
    _, real, _ = make_user()
    ghost = "nobody_" + secrets.token_hex(3)
    real_seq = [_wrong(authed, real, ip="203.0.113.1").json() for _ in range(7)]
    real_sleeps = list(sleeps)
    sleeps.clear()
    ghost_seq = [_wrong(authed, ghost, ip="203.0.113.2").json() for _ in range(7)]
    assert ghost_seq == real_seq
    assert sleeps == real_sleeps == [2, 4]


def test_throttle_missing_client_ip_shares_direct_bucket(authed, make_user, sleeps):
    from backend import users

    names = [make_user()[1] for _ in range(6)]
    for n in names:
        _login(authed, n, "wrong")
    assert ("ip", "direct") in users._FAILS and sleeps == [2]


def test_throttle_success_clears_username_count(authed, make_user, sleeps):
    _, name, pw = make_user()
    for _ in range(4):
        _wrong(authed, name, ip="203.0.113.11")
    assert _login(authed, name, pw, ip="203.0.113.12").status_code == 200
    for _ in range(5):
        r = _wrong(authed, name, ip="203.0.113.13")
        assert r.json()["slowed"] is False
    assert sleeps == []


def test_throttle_idle_entries_pruned(monkeypatch):
    from backend import users

    clock = [1000.0]
    monkeypatch.setattr(users, "_now", lambda: clock[0])
    for _ in range(5):
        users.record_failure("alex_x", "203.0.113.5")
    assert users.throttle_delay("alex_x", "203.0.113.5") == 2
    clock[0] += 901
    assert users.throttle_delay("alex_x", "203.0.113.5") == 0
    assert len(users._FAILS) == 0


def test_throttle_table_is_bounded(monkeypatch):
    from backend import users

    tick = iter(range(10**6))
    monkeypatch.setattr(users, "_now", lambda: float(next(tick)))
    for i in range(users.MAX_KEYS + 1):
        users.record_failure(f"sam_{i}", "203.0.113.5")
    assert len(users._FAILS) <= users.MAX_KEYS
    assert ("u", f"sam_{users.MAX_KEYS}") in users._FAILS
    assert ("u", "sam_0") not in users._FAILS


# ---- Phase 46-02: PUT /auth/password (AUTH-06) ----


def _session(uid: int) -> dict:
    from backend import users

    token, _ = users.create_session(uid, False)
    return {"X-Monai-Session": token}


def _put(c, headers, current, new):
    return c.put("/auth/password", headers=headers, json={"current_password": current, "new_password": new})


def _me(c, headers):
    return c.get("/auth/me", headers=headers).status_code


def test_password_change_signs_out_other_sessions(authed, make_user):
    from backend import users

    uid, _, pw = make_user()
    other_uid, _, _ = make_user("sam")
    a, b, bystander = _session(uid), _session(uid), _session(other_uid)
    new = secrets.token_urlsafe(14)
    r = _put(authed, a, pw, new)
    assert r.status_code == 200 and r.json() == {"ok": True}
    with engine.connect() as c:
        stored = c.execute(text("SELECT password_hash FROM users WHERE id = :i"), {"i": uid}).scalar_one()
    assert users.verify_password(new, stored) is True
    assert users.verify_password(pw, stored) is False
    assert _me(authed, b) == 401
    assert _me(authed, a) == 200
    assert _me(authed, bystander) == 200


@pytest.mark.parametrize(
    "new,status,detail",
    [
        ("x" * 9, 422, "Use at least 10 characters."),
        ("", 422, "Use at least 10 characters."),
        ("x" * 257, 422, "Use 256 characters or fewer."),
        ("x" * 10, 200, None),
        ("x" * 256, 200, None),
    ],
)
def test_password_change_length_boundaries(authed, make_user, new, status, detail):
    uid, _, pw = make_user()
    r = _put(authed, _session(uid), pw, new)
    assert r.status_code == status, r.text
    if detail:
        assert r.json()["detail"] == detail


def test_password_change_counts_code_points_not_bytes(authed, make_user):
    uid, name, pw = make_user()
    new = "\U0001f600" * 256  # 1,024 UTF-8 bytes
    assert len(new.encode()) == 1024
    assert _put(authed, _session(uid), pw, new).status_code == 200
    assert _login(authed, name, new, ip="203.0.113.21").status_code == 200


def test_password_change_no_unicode_normalization(authed, make_user):
    from backend import users

    uid, _, pw = make_user()
    pre = "é" * 10
    assert _put(authed, _session(uid), pw, pre).status_code == 200
    with engine.connect() as c:
        stored = c.execute(text("SELECT password_hash FROM users WHERE id = :i"), {"i": uid}).scalar_one()
    assert users.verify_password(pre, stored) is True
    assert users.verify_password("é" * 10, stored) is False


@pytest.mark.parametrize("current", ["wrong-" + "x" * 8, ""])
def test_password_change_wrong_current_is_422(authed, make_user, current):
    uid, _, _ = make_user()
    r = _put(authed, _session(uid), current, "a-fine-new-password")
    assert r.status_code == 422
    assert r.json()["detail"] == "That isn't your current password."


def test_password_change_checks_length_before_hashing(authed, make_user, monkeypatch):
    from backend import users

    uid, _, _ = make_user()
    headers = _session(uid)
    calls: list[int] = []
    real = users._scrypt
    monkeypatch.setattr(users, "_scrypt", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    r = _put(authed, headers, "wrong-current", "x" * 9)
    assert r.status_code == 422 and r.json()["detail"] == "Use at least 10 characters."
    assert calls == []


# ---- Phase 46-03: reset-link CLI and POST /auth/reset (AUTH-09) ----


def _reset_link(capsys, name):
    """Run the CLI in-process; returns (exit code, stdout, stderr). Never a subprocess."""
    from backend import users

    capsys.readouterr()
    code = users.main(["reset-link", name])
    out = capsys.readouterr()
    return code, out.out, out.err


def _link_token(out: str) -> str:
    lines = [ln for ln in out.splitlines() if ln.startswith("/reset/")]
    assert len(lines) == 1, out
    assert re.match(r"^/reset/[A-Za-z0-9_-]{43}$", lines[0])
    return lines[0].removeprefix("/reset/")


def _check(c, token):
    return c.post("/auth/reset/check", json={"token": token})


def _redeem(c, token, pw):
    return c.post("/auth/reset", json={"token": token, "new_password": pw})


def _token_rows(uid):
    with engine.connect() as c:
        return c.execute(
            text("SELECT kind, token_hash, created_at, expires_at, used_at FROM user_tokens WHERE user_id = :u"),
            {"u": uid},
        ).all()


def _counts_users_tokens():
    with engine.connect() as c:
        return c.execute(text("SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM user_tokens)")).one()


def test_reset_link_tracer(authed, make_user, capsys):
    uid, name, _ = make_user()
    code, out, err = _reset_link(capsys, name.upper())
    assert code == 0, err
    token = _link_token(out)
    rows = _token_rows(uid)
    assert len(rows) == 1 and rows[0].kind == "reset"
    assert rows[0].token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert str(rows[0].expires_at - rows[0].created_at) == "1 day, 0:00:00"

    r = _check(authed, token)
    assert r.status_code == 200 and r.json() == {"state": "ok", "username": name}
    assert r.headers["cache-control"] == "no-store"

    new = secrets.token_urlsafe(12)
    r = _redeem(authed, token, new)
    assert r.status_code == 200, r.text
    session = r.json()["token"]
    assert re.match(_TOKEN_RE, session)
    me = authed.get("/auth/me", headers={"X-Monai-Session": session})
    assert me.status_code == 200 and me.json()["username"] == name
    assert _login(authed, name, new).status_code == 200

    r = _redeem(authed, token, secrets.token_urlsafe(12))
    assert r.status_code == 400 and r.json() == {"state": "used"}
    assert _check(authed, token).json() == {"state": "used", "username": None}


def test_reset_link_unknown_user_creates_nothing(make_user, capsys):
    make_user()
    before = _counts_users_tokens()
    code, out, err = _reset_link(capsys, f"nobody_{secrets.token_hex(3)}")
    assert code == 1 and "No user named" in err and "/reset/" not in out
    assert _counts_users_tokens() == before


def test_reset_link_reissue_keeps_only_latest(authed, make_user, capsys):
    uid, name, _ = make_user()
    first = _link_token(_reset_link(capsys, name)[1])
    second = _link_token(_reset_link(capsys, name)[1])
    assert _check(authed, first).json()["state"] == "invalid"
    assert _check(authed, second).json()["state"] == "ok"
    assert len(_token_rows(uid)) == 1


def test_reset_expired_token_is_invalid(authed, make_user, capsys):
    uid, name, _ = make_user()
    token = _link_token(_reset_link(capsys, name)[1])
    with engine.begin() as c:
        c.execute(text("UPDATE user_tokens SET expires_at = now() WHERE user_id = :u"), {"u": uid})
    assert _check(authed, token).json() == {"state": "invalid", "username": None}
    r = _redeem(authed, token, secrets.token_urlsafe(12))
    assert r.status_code == 400 and r.json() == {"state": "invalid"}


def test_reset_short_password_leaves_link_working(authed, make_user, capsys):
    _, name, _ = make_user()
    token = _link_token(_reset_link(capsys, name)[1])
    r = _redeem(authed, token, "x" * 9)
    assert r.status_code == 422 and r.json()["detail"] == "Use at least 10 characters."
    assert _check(authed, token).json()["state"] == "ok"


def test_reset_concurrent_redeem_one_winner(authed, make_user, capsys):
    _, name, _ = make_user()
    token = _link_token(_reset_link(capsys, name)[1])
    barrier = threading.Barrier(2)
    results: list[tuple[int, dict]] = []

    def go():
        barrier.wait()
        r = _redeem(authed, token, secrets.token_urlsafe(12))
        results.append((r.status_code, r.json()))

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(s for s, _ in results) == [200, 400]
    assert [b for s, b in results if s == 400] == [{"state": "used"}]


def test_reset_ends_existing_sessions(authed, make_user, capsys):
    uid, name, _ = make_user()
    old = _session(uid)
    token = _link_token(_reset_link(capsys, name)[1])
    assert _me(authed, old) == 200
    assert _redeem(authed, token, secrets.token_urlsafe(12)).status_code == 200
    assert _me(authed, old) == 401


def test_reset_token_never_logged(authed, make_user, capsys, caplog):
    import logging

    _, name, _ = make_user()
    with caplog.at_level(logging.DEBUG):
        token = _link_token(_reset_link(capsys, name)[1])
        _check(authed, token)
        _redeem(authed, token, secrets.token_urlsafe(12))
    assert token not in caplog.text


@pytest.mark.parametrize("argv", [[], ["reset-link"], ["reset-link", "a", "b"], ["other", "x"]])
def test_reset_cli_bad_usage(argv, capsys):
    from backend import users

    before = _counts_users_tokens()
    capsys.readouterr()
    code = users.main(argv)
    err = capsys.readouterr().err
    assert code != 0 and "usage" in err.lower()
    assert _counts_users_tokens() == before


def test_reset_routes_need_api_key(client, api_key):
    assert client.post("/auth/reset/check", json={"token": "x"}).status_code == 401
    assert client.post("/auth/reset", json={"token": "x", "new_password": "y" * 12}).status_code == 401
