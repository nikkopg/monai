"""
Skill routes (Phase 40): list, view and switch the owner's SKILL.md packs.

All three routes are admin-only and sit behind require_api_key. A request `name` is matched against
the scan listing and never joined into a path. Enabling echoes the hash the owner
viewed (A-02): a file edited after the panel opened answers 409, so approval
always binds to the exact text that was seen. Every toggle writes an audit row in
the same commit as the setting.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend import skills
from backend.auth import require_admin, require_api_key
from backend.db import get_session
from backend.models import AppSetting, AuditLog

router = APIRouter()


class SkillToggle(BaseModel):
    enabled: bool
    hash: str | None = None


def _find(name: str) -> skills.Skill:
    s = next((x for x in skills.scan() if x.name == name), None)
    if s is None:
        raise HTTPException(404, "No such skill")
    return s


@router.get("/skills", dependencies=[Depends(require_api_key), Depends(require_admin)])
def list_skills(db: Session = Depends(get_session)):
    enabled = skills.read_enabled(db)
    found = skills.scan()
    rows = [
        {
            "name": s.name,
            "description": s.description,
            "valid": s.valid,
            "reason": s.reason,
            "enabled": s.name in enabled,
            "changed": s.name in enabled and enabled[s.name] != s.hash,
            "declares_allowed_tools": s.allowed_tools,
        }
        for s in found
    ]
    # WR-04: an approval whose folder is gone is still listed, so it can be revoked.
    names = {s.name for s in found}
    rows += [
        {"name": n, "description": "", "valid": False, "reason": "skill folder not found",
         "enabled": True, "changed": True, "declares_allowed_tools": False}
        for n in sorted(enabled) if n not in names
    ]
    return rows


@router.get("/skills/{name}", dependencies=[Depends(require_api_key), Depends(require_admin)])
def get_skill(name: str):
    s = _find(name)
    if not s.valid:
        raise HTTPException(422, s.reason)
    try:
        return skills.detail(s)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.put("/skills/{name}", dependencies=[Depends(require_api_key), Depends(require_admin)])
def put_skill(name: str, body: SkillToggle, db: Session = Depends(get_session)):
    cur = dict(skills.read_enabled(db))
    prior = cur.get(name)
    if body.enabled:
        s = _find(name)
        if not s.valid:
            raise HTTPException(422, s.reason)
        if body.hash != s.hash:
            raise HTTPException(409, "This skill changed after you opened it. Review it again.")
        cur[name] = s.hash
    else:
        # WR-04: revoking needs no valid pack, or any folder at all, so an
        # approval can always be withdrawn. Only an unknown, unapproved name is 404.
        if prior is None:
            _find(name)
        cur.pop(name, None)
    row = db.get(AppSetting, skills.KEY_SKILLS_ENABLED) or AppSetting(key=skills.KEY_SKILLS_ENABLED)
    row.value = cur  # a new dict: in-place JSONB mutation is not tracked
    row.updated_at = datetime.now(timezone.utc)
    db.merge(row)
    db.add(AuditLog(entity="skill", entity_id=None, operation="enable" if body.enabled else "disable",
                    before={"enabled": prior is not None, "hash": prior},
                    after={"name": name, "enabled": body.enabled, "hash": cur.get(name)}))
    db.commit()  # one transaction: setting + audit row
    return {"name": name, "enabled": body.enabled}
