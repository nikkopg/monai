"""
Admin console routes (Phase 51): invites, the users list, reset links, deactivate/reactivate and the activity log.

Every route Depends(require_admin). These routes read only the users, user_tokens and audit_log
tables and never an owned table, which the scope guard proves by having no entry for this file.
An invite token is returned once, no-store; the backend never builds, logs or audits a link.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from backend import users
from backend.auth import require_admin, require_api_key

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}


@router.post("/admin/invites", dependencies=[Depends(require_api_key)])
async def create_invite(p: users.Principal = Depends(require_admin)):
    invite_id, token, created, expires = await run_in_threadpool(users.create_invite, p.user_id)
    return JSONResponse(
        {"id": invite_id, "token": token, "created_at": created.isoformat(), "expires_at": expires.isoformat()},
        headers=_NO_STORE,
    )


@router.get("/admin/invites", dependencies=[Depends(require_api_key)])
async def list_invites(p: users.Principal = Depends(require_admin)):
    rows = await run_in_threadpool(users.list_pending_invites)
    return [{"id": r["id"], "created_at": r["created_at"].isoformat(), "expires_at": r["expires_at"].isoformat()} for r in rows]


@router.delete("/admin/invites/{invite_id}", status_code=204, dependencies=[Depends(require_api_key)])
async def revoke_invite(invite_id: int, p: users.Principal = Depends(require_admin)):
    try:
        await run_in_threadpool(users.revoke_invite, invite_id, p.user_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return Response(status_code=204)


def _user_json(u: dict) -> dict:
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in u.items()}


@router.get("/admin/users", dependencies=[Depends(require_api_key)])
async def list_users(p: users.Principal = Depends(require_admin)):
    return [_user_json(u) for u in await run_in_threadpool(users.list_users)]


@router.post("/admin/users/{user_id}/reset-link", dependencies=[Depends(require_api_key)])
async def make_reset_link(user_id: int, p: users.Principal = Depends(require_admin)):
    try:
        token, username, expires = await run_in_threadpool(users.issue_reset_link, user_id, p.user_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return JSONResponse({"token": token, "expires_at": expires.isoformat(), "username": username}, headers=_NO_STORE)


async def _set_active(user_id: int, active: bool, p: users.Principal) -> dict:
    try:
        return _user_json(await run_in_threadpool(users.set_active, user_id, active, p.user_id))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/admin/users/{user_id}/deactivate", dependencies=[Depends(require_api_key)])
async def deactivate_user(user_id: int, p: users.Principal = Depends(require_admin)):
    return await _set_active(user_id, False, p)


@router.post("/admin/users/{user_id}/reactivate", dependencies=[Depends(require_api_key)])
async def reactivate_user(user_id: int, p: users.Principal = Depends(require_admin)):
    return await _set_active(user_id, True, p)


@router.get("/admin/activity", dependencies=[Depends(require_api_key)])
async def activity(p: users.Principal = Depends(require_admin)):
    return [{"at": r["at"].isoformat(), "sentence": r["sentence"]} for r in await run_in_threadpool(users.activity_rows)]
