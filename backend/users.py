"""
Users, passwords and sessions (Phase 46).

Passwords are hashed with stdlib scrypt (N=2**17, r=8, p=1). That costs about 128 MiB
per hash, above OpenSSL's 32 MiB default, so every call passes maxmem=2**28. A
threading semaphore keeps at most two hashes running at once, which bounds memory when
sign-ins arrive together (the call runs in worker threads, so asyncio primitives would
not do). Stored hashes are self-describing: `scrypt$17$8$1$<base64 salt>$<base64 hash>`.

Sessions are server-side rows. The raw token is `secrets.token_urlsafe(32)` (43 chars),
returned once at sign-in; only its SHA-256 hex is stored. Expiry is fixed (no per-request
write) and computed by Postgres now() plus an interval, never from a client clock.
Token secrets and passwords are never logged.

All SQL is text() with bound parameters through backend.db.engine.

Reset links (AUTH-09): `python -m backend.users reset-link <username>` prints a one-time
`/reset/<token>` path for an existing user (it never creates one). It writes to the database
DATABASE_URL names; in the container that is the live database, so the owner runs it
(`docker compose exec backend python -m backend.users reset-link <username>`). The token goes
to stdout with print(), never to logging; only its SHA-256 is stored, and it expires after 24 hours.

Invites (Phase 51): an admin creates a one-time invite token (72 hours, only its SHA-256 stored, shown
once, never logged or written to audit_log). `redeem_invite` is the only code that creates a user, so
nobody joins without an invite, and it always inserts is_admin as false. users.last_login_at is set by
_insert_session, so sign-in, reset redeem and invite redeem all record it. users.preferences is a
per-user jsonb the allowlisted PUT /me/preferences merges into. The setup walkthrough's state
(Phase 52) is users.onboarding_state plus onboarded_at, read and saved by setup_of and save_setup.
"""

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from backend.db import engine

LOG_N = 17
R = 8
P = 1
MAXMEM = 2**28
SALT_BYTES = 16
KEY_BYTES = 32
SESSION_HOURS = 12
REMEMBER_DAYS = 30
RESET_HOURS = 24
INVITE_HOURS = 72

# The exact messages the invite form shows (UI-SPEC); the 422 detail is one of these strings.
USERNAME_RULE = "Use 3 to 32 letters, numbers, dots, dashes or underscores."
USERNAME_TAKEN = "That username is taken. Choose another."
DISPLAY_RULE = "Use 64 characters or fewer, with no tabs or line breaks."
ADMIN_DEACTIVATE = "The admin can't be deactivated"
ADMIN_STATUS = "The admin's status can't be changed"
ADMIN_RESET = "Change the admin's password in the Password card"
_USERNAME_RE = re.compile(r"[A-Za-z0-9._-]{3,32}")

_HASH_SEM = threading.Semaphore(2)

# Login throttle (AUTH-03): slows, never locks. Looked up through the module at call time
# so tests can replace the clock and the sleep.
FREE_FAILURES = 5
MAX_DELAY = 8
IDLE_SECONDS = 900
MAX_KEYS = 10_000
_now = time.monotonic
_sleep = asyncio.sleep
# ponytail: in-memory and per-process; needs a shared store if uvicorn ever runs more than one worker.
# Insertion order is recency order (record_failure re-inserts), so pruning and eviction walk from the front.
_FAILS: dict[tuple[str, str], tuple[int, float]] = {}


@dataclass(frozen=True)
class Principal:
    """Who a request acts as. session_id is None for the key-only admin service principal."""

    user_id: int
    username: str
    display_name: str | None
    is_admin: bool
    session_id: int | None


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _scrypt(password: bytes, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _HASH_SEM:
        return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=KEY_BYTES)


def _pw_bytes(pw: str) -> bytes:
    # Exact UTF-8, no trimming, no normalisation; surrogatepass keeps a lone surrogate from raising.
    return pw.encode("utf-8", "surrogatepass")


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(_pw_bytes(pw), salt, 2**LOG_N, R, P)
    return f"scrypt${LOG_N}${R}${P}${_b64(salt)}${_b64(digest)}"


# Never matches (the digest is not any real scrypt output) and needs no precompute; it
# makes a missing, NULL or malformed hash cost exactly one scrypt like a real one.
_DUMMY_HASH = f"scrypt${LOG_N}${R}${P}${_b64(bytes(SALT_BYTES))}${_b64(bytes(KEY_BYTES))}"


def _parse(stored: str):
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise ValueError("not an scrypt hash")
    n, r, p = (2 ** int(parts[1]), int(parts[2]), int(parts[3]))
    return n, r, p, base64.b64decode(parts[4], validate=True), base64.b64decode(parts[5], validate=True)


def verify_password(pw: str, stored: str | None) -> bool:
    """One scrypt computation whatever `stored` is; a NULL or unparseable value runs the dummy."""
    try:
        if stored is None:
            raise ValueError("no hash")
        n, r, p, salt, expected = _parse(stored)
        real = True
    except ValueError:
        n, r, p, salt, expected = _parse(_DUMMY_HASH)
        real = False
    got = _scrypt(_pw_bytes(pw), salt, n, r, p)
    return hmac.compare_digest(got, expected) and real


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def authenticate(username: str, password: str) -> int | None:
    """User id when the credentials match an active user, else None; one scrypt either way."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id, password_hash, is_active FROM users WHERE lower(username) = lower(:u)"),
            {"u": username.strip()},
        ).first()
    usable = row is not None and row.is_active and row.password_hash is not None
    ok = verify_password(password, row.password_hash if usable else None)
    return row.id if usable and ok else None


def _insert_session(conn, user_id: int, remember: bool) -> tuple[str, datetime]:
    raw = secrets.token_urlsafe(32)
    interval = f"{REMEMBER_DAYS} days" if remember else f"{SESSION_HOURS} hours"
    conn.execute(text("DELETE FROM sessions WHERE expires_at <= now()"))
    exp = conn.execute(
        text(
            "INSERT INTO sessions (user_id, token_hash, expires_at) "
            "VALUES (:u, :h, now() + CAST(:i AS interval)) RETURNING expires_at"
        ),
        {"u": user_id, "h": token_hash(raw), "i": interval},
    ).scalar_one()
    conn.execute(text("UPDATE users SET last_login_at = now() WHERE id = :u"), {"u": user_id})
    return raw, exp


def create_session(user_id: int, remember: bool) -> tuple[str, datetime]:
    """Insert a fresh session; returns (raw token, expires_at)."""
    with engine.begin() as conn:
        return _insert_session(conn, user_id, remember)


def principal_for(token: str | None) -> Principal | None:
    """None token: the admin service principal. A string (even "") must be a live session."""
    with engine.connect() as conn:
        if token is None:
            row = conn.execute(
                text(
                    "SELECT id, username, display_name, is_admin, NULL AS sid "
                    "FROM users WHERE is_admin AND is_active"
                )
            ).first()
        else:
            row = conn.execute(
                text(
                    "SELECT u.id, u.username, u.display_name, u.is_admin, s.id AS sid "
                    "FROM sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE s.token_hash = :h AND s.expires_at > now() AND u.is_active"
                ),
                {"h": token_hash(token)},
            ).first()
    if row is None:
        return None
    return Principal(row.id, row.username, row.display_name, row.is_admin, row.sid)


def admin_user_id() -> int:
    """The admin's id for entry points with no request, until Phase 50 (D-11)."""
    admin = principal_for(None)
    if admin is None:
        raise RuntimeError("no active admin")
    return admin.user_id


def active_user_ids() -> list[int]:
    """Ids of the active users in id order: the people a per-user background job runs for (D-21)."""
    with engine.connect() as conn:
        return list(conn.execute(text("SELECT id FROM users WHERE is_active ORDER BY id")).scalars())


def is_admin(uid: int | None) -> bool:
    """True for an active admin; False for None or a missing/inactive user (fails closed)."""
    if uid is None:
        return False
    with engine.connect() as conn:
        return bool(conn.execute(
            text("SELECT is_admin FROM users WHERE id = :i AND is_active"), {"i": uid}
        ).scalar())


def end_session(session_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM sessions WHERE id = :i"), {"i": session_id})


def set_password(user_id: int, password: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET password_hash = :h WHERE id = :i"),
            {"h": hash_password(password), "i": user_id},
        )


def _keys(username: str, client_ip: str | None) -> list[tuple[str, str]]:
    return [("u", username.strip().lower()), ("ip", client_ip or "direct")]


def _prune() -> None:
    cutoff = _now() - IDLE_SECONDS
    while _FAILS:
        k = next(iter(_FAILS))
        if _FAILS[k][1] > cutoff:
            break
        del _FAILS[k]


def throttle_delay(username: str, client_ip: str | None) -> float:
    """Seconds to wait before verifying: 0 for the first FREE_FAILURES, then 2, 4, 8 (cap)."""
    _prune()
    count = max((_FAILS.get(k, (0, 0.0))[0] for k in _keys(username, client_ip)), default=0)
    return 0 if count < FREE_FAILURES else min(2 ** (count - 4), MAX_DELAY)


def record_failure(username: str, client_ip: str | None) -> None:
    now = _now()
    for k in _keys(username, client_ip):
        _FAILS[k] = (_FAILS.pop(k, (0, 0.0))[0] + 1, now)
    while len(_FAILS) > MAX_KEYS:
        del _FAILS[next(iter(_FAILS))]


def record_success(username: str) -> None:
    """Clears the username count only; the address count ages out on its own."""
    _FAILS.pop(("u", username.strip().lower()), None)


def check_new_password(pw: str) -> None:
    """Length in code points (len); no normalisation, no strip. Messages are the UI's own copy."""
    if len(pw) < 10:
        raise ValueError("Use at least 10 characters.")
    if len(pw) > 256:
        raise ValueError("Use 256 characters or fewer.")


def change_password(user_id: int, session_id: int | None, current: str, new: str) -> None:
    """Replace the hash and end every other session; session_id None (key-only) ends all of them."""
    check_new_password(new)  # before any scrypt, so an out-of-range password costs no hash
    with engine.connect() as conn:
        stored = conn.execute(text("SELECT password_hash FROM users WHERE id = :i"), {"i": user_id}).scalar()
    if not verify_password(current, stored):
        raise ValueError("That isn't your current password.")
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET password_hash = :h WHERE id = :i"),
            {"h": hash_password(new), "i": user_id},
        )
        conn.execute(
            text("DELETE FROM sessions WHERE user_id = :u AND id IS DISTINCT FROM :s"),
            {"u": user_id, "s": session_id},
        )


def issue_reset_token(username: str, *, actor_id: int | None = None) -> tuple[str, str, datetime] | None:
    """New 24 h reset link for an existing user: (raw token, stored username, expires_at); None if no such user.

    Older unused reset tokens of that user are deleted so only the latest link works. Never inserts a user.
    The audit row's actor is the admin who asked, or NULL for the CLI.
    """
    with engine.begin() as conn:
        user = conn.execute(
            text("SELECT id, username FROM users WHERE lower(username) = lower(:u)"), {"u": username.strip()}
        ).first()
        if user is None:
            return None
        conn.execute(
            text("DELETE FROM user_tokens WHERE user_id = :u AND kind = 'reset' AND used_at IS NULL"),
            {"u": user.id},
        )
        raw = secrets.token_urlsafe(32)
        exp = conn.execute(
            text(
                "INSERT INTO user_tokens (user_id, kind, token_hash, expires_at) "
                "VALUES (:u, 'reset', :h, now() + CAST(:i AS interval)) RETURNING expires_at"
            ),
            {"u": user.id, "h": token_hash(raw), "i": f"{RESET_HOURS} hours"},
        ).scalar_one()
        _audit(conn, user.id, "create", {"user_id": user.id, "username": user.username}, actor_id, "user_reset")
    return raw, user.username, exp


def check_reset_token(token: str) -> tuple[str, str | None]:
    """("ok", username) for an active person's live link, ("used", None) once redeemed, else ("invalid", None).
    Spends nothing."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT u.username, t.used_at IS NOT NULL AS used, t.expires_at > now() AND u.is_active AS live "
                "FROM user_tokens t JOIN users u ON u.id = t.user_id "
                "WHERE t.token_hash = :h AND t.kind = 'reset'"
            ),
            {"h": token_hash(token)},
        ).first()
    if row is None:
        return "invalid", None
    if row.used:
        return "used", None
    return ("ok", row.username) if row.live else ("invalid", None)


def redeem_reset(token: str, new_password: str) -> str:
    """Spend a reset link: set the password, end the user's sessions, return a new session token.

    ValueError (password out of range) leaves the link unspent; LookupError("used" | "invalid") means no row won
    or the person is deactivated, which also leaves it unspent.
    """
    check_new_password(new_password)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "UPDATE user_tokens SET used_at = now() "
                "WHERE token_hash = :h AND kind = 'reset' AND used_at IS NULL AND expires_at > now() "
                "RETURNING user_id"
            ),
            {"h": token_hash(token)},
        ).first()
        if row is None:
            used = conn.execute(
                text("SELECT used_at IS NOT NULL FROM user_tokens WHERE token_hash = :h AND kind = 'reset'"),
                {"h": token_hash(token)},
            ).scalar()
            raise LookupError("used" if used else "invalid")
        username = conn.execute(
            text("UPDATE users SET password_hash = :h WHERE id = :i AND is_active RETURNING username"),
            {"h": hash_password(new_password), "i": row.user_id},
        ).scalar()
        if username is None:
            raise LookupError("invalid")  # rolls back the token spend
        conn.execute(text("DELETE FROM sessions WHERE user_id = :u"), {"u": row.user_id})
        _audit(conn, row.user_id, "redeem", {"user_id": row.user_id, "username": username}, row.user_id, "user_reset")
        raw, _ = _insert_session(conn, row.user_id, False)
    return raw


def _audit(conn, entity_id: int, operation: str, after: dict, actor_id: int | None, entity: str = "user_invite") -> None:
    """One audit_log row. `after` holds plain ids and strings only: no token, no hash, no Decimal."""
    conn.execute(
        text(
            "INSERT INTO audit_log (entity, entity_id, operation, after, user_id) "
            "VALUES (:n, :e, :o, CAST(:a AS jsonb), :u)"
        ),
        {"n": entity, "e": entity_id, "o": operation, "a": json.dumps(after), "u": actor_id},
    )


def _check_new_user(username: str, display_name: str | None) -> tuple[str, str | None]:
    """Cleaned (username, display name) or ValueError with the UI's message. Runs before any DB work or scrypt."""
    name = username.strip()
    if not _USERNAME_RE.fullmatch(name):
        raise ValueError(USERNAME_RULE)
    display = (display_name or "").strip() or None
    if display is not None and (len(display) > 64 or any(unicodedata.category(c).startswith("C") for c in display)):
        raise ValueError(DISPLAY_RULE)
    return name, display


def create_invite(actor_id: int) -> tuple[int, str, datetime, datetime]:
    """New 72 h invite: (id, raw token, created_at, expires_at). The raw token is returned once and never stored."""
    raw = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "INSERT INTO user_tokens (kind, token_hash, expires_at) "
                "VALUES ('invite', :h, now() + CAST(:i AS interval)) RETURNING id, created_at, expires_at"
            ),
            {"h": token_hash(raw), "i": f"{INVITE_HOURS} hours"},
        ).one()
        _audit(conn, row.id, "create", {"invite_id": row.id}, actor_id)
    return row.id, raw, row.created_at, row.expires_at


def check_invite_token(token: str) -> str:
    """"ok", "used", "expired" or "invalid" (no such invite, or revoked). Spends nothing."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT used_at IS NOT NULL AS used, expires_at <= now() AS expired "
                "FROM user_tokens WHERE token_hash = :h AND kind = 'invite'"
            ),
            {"h": token_hash(token)},
        ).first()
    if row is None:
        return "invalid"
    return "used" if row.used else "expired" if row.expired else "ok"


def redeem_invite(token: str, username: str, display_name: str | None, password: str) -> str:
    """Spend an invite and create the user (never an admin); returns a new session token.

    ValueError (a field out of range, or the username taken) leaves the invite unspent;
    LookupError("used" | "expired" | "invalid") means no row won.
    """
    name, display = _check_new_user(username, display_name)
    check_new_password(password)  # both before the transaction, so a bad field costs no hash
    with engine.begin() as conn:
        won = conn.execute(
            text(
                "UPDATE user_tokens SET used_at = now() "
                "WHERE token_hash = :h AND kind = 'invite' AND used_at IS NULL AND expires_at > now() "
                "RETURNING id"
            ),
            {"h": token_hash(token)},
        ).first()
        if won is None:
            state = conn.execute(
                text(
                    "SELECT CASE WHEN used_at IS NOT NULL THEN 'used' WHEN expires_at <= now() THEN 'expired' END "
                    "FROM user_tokens WHERE token_hash = :h AND kind = 'invite'"
                ),
                {"h": token_hash(token)},
            ).scalar()
            raise LookupError(state or "invalid")
        uid = conn.execute(
            text(
                "INSERT INTO users (username, display_name, password_hash, is_admin) "
                "VALUES (:n, :d, :p, false) ON CONFLICT DO NOTHING RETURNING id"
            ),
            {"n": name, "d": display, "p": hash_password(password)},
        ).scalar()
        if uid is None:
            raise ValueError(USERNAME_TAKEN)  # rolls the spent invite back
        conn.execute(text("UPDATE user_tokens SET user_id = :u WHERE id = :i"), {"u": uid, "i": won.id})
        _audit(conn, won.id, "redeem", {"invite_id": won.id, "user_id": uid, "username": name}, uid)
        raw, _ = _insert_session(conn, uid, False)
    return raw


def list_pending_invites() -> list[dict]:
    """Unused, unexpired invites, newest first: {id, created_at, expires_at}. Never the token or its hash."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, created_at, expires_at FROM user_tokens "
                "WHERE kind = 'invite' AND used_at IS NULL AND expires_at > now() "
                "ORDER BY created_at DESC, id DESC"
            )
        ).all()
    return [{"id": r.id, "created_at": r.created_at, "expires_at": r.expires_at} for r in rows]


def revoke_invite(invite_id: int, actor_id: int) -> None:
    """Delete an unused, unexpired invite; LookupError("Invite not found") for a used, expired or missing one."""
    with engine.begin() as conn:
        gone = conn.execute(
            text(
                "DELETE FROM user_tokens WHERE id = :i AND kind = 'invite' AND used_at IS NULL "
                "AND expires_at > now() RETURNING id"
            ),
            {"i": invite_id},
        ).first()
        if gone is None:
            raise LookupError("Invite not found")
        _audit(conn, gone.id, "delete", {"invite_id": gone.id}, actor_id)


_USER_FIELDS = "id, username, display_name, is_admin, is_active, created_at, last_login_at"


def list_users() -> list[dict]:
    """Everyone, admin first then by shown name: the seven user fields and nothing from an owned table."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"SELECT {_USER_FIELDS} FROM users ORDER BY is_admin DESC, lower(COALESCE(display_name, username)), id")
        ).mappings().all()
    return [dict(r) for r in rows]


def set_active(user_id: int, active: bool, actor_id: int) -> dict:
    """Deactivate or reactivate a non-admin; returns the user row.

    Deactivating ends the person's sessions and unused reset links in the same transaction; their data and
    memberships stay. Asking for the state the user is already in changes and audits nothing.
    LookupError for a missing user, ValueError for the admin.
    """
    with engine.begin() as conn:
        done = conn.execute(
            text(
                "UPDATE users SET is_active = :a WHERE id = :i AND NOT is_admin AND is_active <> :a "
                "RETURNING id, username"
            ),
            {"a": active, "i": user_id},
        ).first()
        if done is None:
            known = conn.execute(text("SELECT is_admin FROM users WHERE id = :i"), {"i": user_id}).first()
            if known is None:
                raise LookupError("User not found")
            if known.is_admin:
                raise ValueError(ADMIN_STATUS if active else ADMIN_DEACTIVATE)
        else:
            if not active:
                conn.execute(text("DELETE FROM sessions WHERE user_id = :u"), {"u": user_id})
                conn.execute(
                    text("DELETE FROM user_tokens WHERE user_id = :u AND kind = 'reset' AND used_at IS NULL"),
                    {"u": user_id},
                )
            _audit(conn, user_id, "reactivate" if active else "deactivate",
                   {"user_id": user_id, "username": done.username}, actor_id, "user")
        return dict(conn.execute(text(f"SELECT {_USER_FIELDS} FROM users WHERE id = :i"), {"i": user_id}).mappings().one())


def issue_reset_link(user_id: int, actor_id: int) -> tuple[str, str, datetime]:
    """Admin-made reset link for an active non-admin: (raw token, username, expires_at)."""
    with engine.connect() as conn:
        user = conn.execute(
            text("SELECT username, is_admin, is_active FROM users WHERE id = :i"), {"i": user_id}
        ).first()
    if user is None:
        raise LookupError("User not found")
    if user.is_admin:
        raise ValueError(ADMIN_RESET)
    if not user.is_active:
        raise ValueError(f"Reactivate {user.username} before making a reset link")
    issued = issue_reset_token(user.username, actor_id=actor_id)
    if issued is None:  # deleted between the two statements; no route deletes users, so effectively unreachable
        raise LookupError("User not found")
    return issued[0], issued[1], issued[2]


# (entity, operation) -> sentence; {a} is the actor, {u} the person it happened to. Usernames only, never an account name.
_ACTIVITY = {
    ("user_invite", "create"): "{a} made an invite link",
    ("user_invite", "delete"): "{a} revoked an invite link",
    ("user_invite", "redeem"): "{u} joined with an invite link",
    ("user_reset", "create"): "{a} made a reset link for {u}",
    ("user_reset", "redeem"): "{u} set a new password with a reset link",
    ("user", "deactivate"): "{a} deactivated {u}",
    ("user", "reactivate"): "{a} reactivated {u}",
    ("account_member", "add"): "{a} shared an account with {u}",
    ("account_member", "delete"): "{a} stopped sharing an account with {u}",
}


def activity_rows() -> list[dict]:
    """The newest 100 account-admin events as {"at", "sentence"}. Reads the actor name and the audit `after`
    user fields only; the account name that member rows carry is never selected."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT a.created_at, a.entity, a.operation, a.user_id, a.after->>'user_id' AS target_id, "
                "a.after->>'username' AS target, u.username AS actor "
                "FROM audit_log a LEFT JOIN users u ON u.id = a.user_id "
                "WHERE a.entity IN ('user_invite', 'user_reset', 'user', 'account_member') "
                "ORDER BY a.created_at DESC, a.id DESC LIMIT 100"
            )
        ).all()
    out = []
    for r in rows:
        key = (r.entity, r.operation)
        if key == ("user_reset", "create") and r.user_id is None:
            sentence = "A reset link was made for {u}".format(u=r.target)  # the CLI has no signed-in actor
        elif key == ("account_member", "delete") and r.target_id == str(r.user_id):
            sentence = f"{r.target} left a shared account"
        elif key in _ACTIVITY:
            sentence = _ACTIVITY[key].format(a=r.actor or "Someone", u=r.target)
        else:
            continue
        out.append({"at": r.created_at, "sentence": sentence})
    return out


def preferences_of(user_id: int) -> dict:
    with engine.connect() as conn:
        return conn.execute(text("SELECT preferences FROM users WHERE id = :i"), {"i": user_id}).scalar() or {}


def set_preferences(user_id: int, changes: dict) -> dict:
    """Merge `changes` into the user's preferences (other keys untouched); returns the stored dict."""
    with engine.begin() as conn:
        return conn.execute(
            text("UPDATE users SET preferences = preferences || CAST(:p AS jsonb) WHERE id = :i RETURNING preferences"),
            {"p": json.dumps(changes), "i": user_id},
        ).scalar_one()


def _setup(state: dict, onboarded_at: datetime | None) -> dict:
    return {"step": state.get("step"), "skipped": state.get("skipped", []),
            "deferred": state.get("deferred", False), "done": onboarded_at is not None}


def setup_of(user_id: int) -> dict:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT onboarding_state, onboarded_at FROM users WHERE id = :i"), {"i": user_id}
        ).one()
    return _setup(*row)


def save_setup(user_id: int, changes: dict) -> dict:
    """Merge the given setup keys into the user's row; `done` stamps onboarded_at once."""
    state = {k: changes[k] for k in ("step", "skipped", "deferred") if k in changes}
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "UPDATE users SET onboarding_state = onboarding_state || CAST(:s AS jsonb), "
                "onboarded_at = CASE WHEN :done THEN COALESCE(onboarded_at, now()) ELSE onboarded_at END "
                "WHERE id = :i RETURNING onboarding_state, onboarded_at"
            ),
            {"s": json.dumps(state), "done": "done" in changes, "i": user_id},
        ).one()
    return _setup(*row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.users")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("reset-link", help="print a one-time reset link for an existing user").add_argument("username")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # argparse exits on bad usage; the caller wants a code back
        return e.code if isinstance(e.code, int) else 2
    issued = issue_reset_token(args.username)
    if issued is None:
        print(f"No user named {args.username}. This command never creates users.", file=sys.stderr)
        return 1
    raw, _, exp = issued
    print(f"/reset/{raw}")
    print(
        f"Valid until {exp.astimezone(timezone.utc).isoformat(timespec='seconds')} ({RESET_HOURS} hours). "
        "Open it at your monai address. It works once and replaces any earlier link."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
