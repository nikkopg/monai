"""
Sign-in routes (Phase 46): POST /auth/login, GET /auth/me, POST /auth/logout, PUT /auth/password,
POST /auth/reset/check, POST /auth/reset (the last two are for a person who is not signed in yet).
Phase 51 adds POST /auth/invite/check and POST /auth/invite (also for a person who is not signed in:
the invite redeem is the only way a user is created) and PUT /me/preferences (the caller's own row).
Phase 52 adds PUT /me/onboarding (the caller's own setup state) and returns that state from /auth/me.

The password is checked in backend.users (scrypt in a worker thread so the event
loop stays free). Every failure answers the same 401 body. The request body is never
logged, and the token response is no-store.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend import users
from backend.auth import current_user, require_api_key

router = APIRouter()


class LoginRequest(BaseModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=1024)
    remember: bool = False
    # The Next login route forwards the browser address; it keys the per-address throttle.
    client_ip: str | None = Field(default=None, max_length=64)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


class ResetCheckRequest(BaseModel):
    token: str = Field(max_length=128)


class ResetRequest(BaseModel):
    token: str = Field(max_length=128)
    new_password: str = Field(max_length=1024)


class InviteRequest(BaseModel):
    token: str = Field(max_length=128)
    # Wider than the 32 and 64 rules on purpose: the sign-up relay shows users._check_new_user's messages, not a Pydantic list.
    username: str = Field(max_length=1024)
    display_name: str | None = Field(default=None, max_length=1024)
    password: str = Field(max_length=1024)


class PreferencesIn(BaseModel):
    # The allowlist: add a preference key here and nowhere else.
    model_config = ConfigDict(extra="forbid", strict=True)
    hide_amounts: bool | None = None


class OnboardingIn(BaseModel):
    # The allowlist: add a setup key here and nowhere else.
    model_config = ConfigDict(extra="forbid", strict=True)
    step: Literal[1, 2, 3] | None = None
    skipped: list[Literal[1, 2, 3]] | None = Field(default=None, max_length=3)
    deferred: bool | None = None
    done: Literal[True] | None = None

    @field_validator("skipped")
    @classmethod
    def _sorted_unique(cls, v):
        return None if v is None else sorted(set(v))


_NO_STORE = {"Cache-Control": "no-store"}


@router.post("/auth/login", dependencies=[Depends(require_api_key)])
async def login(body: LoginRequest):
    # Throttle state is touched only here, on the event loop thread, so it needs no lock.
    delay = users.throttle_delay(body.username, body.client_ip)
    if delay:
        await users._sleep(delay)  # before verifying, so a correct password waits too
    uid = await run_in_threadpool(users.authenticate, body.username, body.password)
    if uid is None:
        users.record_failure(body.username, body.client_ip)
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid username or password", "slowed": delay > 0},
        )
    users.record_success(body.username)
    token, exp = await run_in_threadpool(users.create_session, uid, body.remember)
    return JSONResponse({"token": token, "expires_at": exp.isoformat()}, headers={"Cache-Control": "no-store"})


@router.get("/auth/me", dependencies=[Depends(require_api_key)])
async def me(p: users.Principal = Depends(current_user)):
    prefs = await run_in_threadpool(users.preferences_of, p.user_id)
    setup = await run_in_threadpool(users.setup_of, p.user_id)
    return {"username": p.username, "display_name": p.display_name, "is_admin": p.is_admin,
            "preferences": prefs, "setup": setup}


@router.put("/me/preferences", dependencies=[Depends(require_api_key)])
async def put_preferences(body: PreferencesIn, p: users.Principal = Depends(current_user)):
    prefs = await run_in_threadpool(users.set_preferences, p.user_id, body.model_dump(exclude_none=True))
    return {"preferences": prefs}


@router.put("/me/onboarding", dependencies=[Depends(require_api_key)])
async def put_onboarding(body: OnboardingIn, p: users.Principal = Depends(current_user)):
    return {"setup": await run_in_threadpool(users.save_setup, p.user_id, body.model_dump(exclude_none=True))}


@router.post("/auth/logout", status_code=204, dependencies=[Depends(require_api_key)])
async def logout(p: users.Principal = Depends(current_user)):
    # A key-only call has no session row: nothing to end.
    if p.session_id is not None:
        await run_in_threadpool(users.end_session, p.session_id)


@router.put("/auth/password", dependencies=[Depends(require_api_key)])
async def change_password(body: PasswordChangeRequest, p: users.Principal = Depends(current_user)):
    # 422, never 401: the UI signs people out on any 401.
    try:
        await run_in_threadpool(
            users.change_password, p.user_id, p.session_id, body.current_password, body.new_password
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"ok": True}


# No current_user on the two reset routes: the person has no session yet.
@router.post("/auth/reset/check", dependencies=[Depends(require_api_key)])
async def reset_check(body: ResetCheckRequest):
    state, name = await run_in_threadpool(users.check_reset_token, body.token)
    return JSONResponse({"state": state, "username": name}, headers=_NO_STORE)


@router.post("/auth/reset", dependencies=[Depends(require_api_key)])
async def reset(body: ResetRequest):
    try:
        token = await run_in_threadpool(users.redeem_reset, body.token, body.new_password)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e), headers=_NO_STORE)
    except LookupError as e:
        return JSONResponse(status_code=400, content={"state": str(e)}, headers=_NO_STORE)
    return JSONResponse({"token": token}, headers=_NO_STORE)


# No current_user on the two invite routes: the person has no account yet.
@router.post("/auth/invite/check", dependencies=[Depends(require_api_key)])
async def invite_check(body: ResetCheckRequest):
    state = await run_in_threadpool(users.check_invite_token, body.token)
    return JSONResponse({"state": state}, headers=_NO_STORE)


@router.post("/auth/invite", dependencies=[Depends(require_api_key)])
async def invite_redeem(body: InviteRequest):
    try:
        token = await run_in_threadpool(
            users.redeem_invite, body.token, body.username, body.display_name, body.password
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e), headers=_NO_STORE)
    except LookupError as e:
        return JSONResponse(status_code=400, content={"state": str(e)}, headers=_NO_STORE)
    return JSONResponse({"token": token}, headers=_NO_STORE)
