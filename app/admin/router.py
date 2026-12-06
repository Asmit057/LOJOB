"""Admin page API: what is happening on the site (users, searches, applications, errors).

Only accounts listed in ADMIN_EMAILS can call these. Admins see counts and error messages, never anyone's resume,
answers, passwords or connection keys.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, select

from app.core.audit import record_audit
from app.core.dependencies import AdminUser, DBSession
from app.database.models import Application, DiscoveryRun, JobMatch, JobSource, User
from app.database.models.applications import ApplicationStatus
from app.database.models.enums import RunStatus
from app.database.models.scheduler import SchedulerState

router = APIRouter(prefix="/admin", tags=["Admin"])


class AdminUserRow(BaseModel):
    id: uuid.UUID
    email: str
    is_active: bool
    email_verified: bool
    created_at: datetime
    last_login_at: datetime | None
    jobs_found: int
    applied: int


async def _count(db: DBSession, stmt: Any) -> int:
    return int(await db.scalar(stmt) or 0)


@router.get("/overview", summary="Site-wide numbers for the admin dashboard")
async def overview(_: AdminUser, db: DBSession) -> dict[str, Any]:
    now = datetime.now(UTC)
    day, week = now - timedelta(hours=24), now - timedelta(days=7)
    users = {
        "total": await _count(db, select(func.count()).select_from(User)),
        "active": await _count(db, select(func.count()).select_from(User).where(User.is_active.is_(True))),
        "verified": await _count(db, select(func.count()).select_from(User).where(User.email_verified_at.is_not(None))),
        "new_7d": await _count(db, select(func.count()).select_from(User).where(User.created_at >= week)),
        "active_7d": await _count(db, select(func.count()).select_from(User).where(User.last_login_at >= week)),
    }
    by_status = dict((await db.execute(select(Application.status, func.count()).where(
        Application.status_changed_at >= day).group_by(Application.status))).all())
    applications = {
        "submitted_24h": await _count(db, select(func.count()).select_from(Application).where(
            Application.submitted_at >= day)),
        "submitted_total": await _count(db, select(func.count()).select_from(Application).where(
            Application.submitted_at.is_not(None))),
        "by_status_24h": {str(k): v for k, v in by_status.items()},
    }
    runs = dict((await db.execute(select(DiscoveryRun.status, func.count()).where(
        DiscoveryRun.started_at >= day).group_by(DiscoveryRun.status))).all())
    searches = {
        "runs_24h": sum(runs.values()),
        "failed_24h": runs.get(RunStatus.FAILED, 0),
        "jobs_found_24h": await _count(db, select(func.count()).select_from(JobMatch).where(
            JobMatch.discovered_at >= day)),
    }
    sources = [{"key": s.key, "name": s.name, "status": s.status, "failures": s.consecutive_failures,
                "last_success_at": s.last_success_at, "last_error": s.last_error}
               for s in (await db.scalars(select(JobSource).order_by(JobSource.name))).all()]
    scheduler_failures = await _count(db, select(func.count()).select_from(SchedulerState).where(
        SchedulerState.last_status == "FAILED"))
    return {"generated_at": now, "users": users, "applications": applications, "searches": searches,
            "sources": sources, "scheduler_failures": scheduler_failures}


@router.get("/users", response_model=list[AdminUserRow])
async def list_users(_: AdminUser, db: DBSession, q: str | None = Query(None, max_length=100),
                     limit: int = Query(100, ge=1, le=500)) -> list[AdminUserRow]:
    stmt = select(User).order_by(User.created_at.desc()).limit(limit)
    if q:
        stmt = stmt.where(User.email.ilike(f"%{q.strip().lower()}%"))
    users = (await db.scalars(stmt)).all()
    ids = [u.id for u in users]
    found = dict((await db.execute(select(JobMatch.user_id, func.count()).where(JobMatch.user_id.in_(ids))
                                   .group_by(JobMatch.user_id))).all()) if ids else {}
    applied = dict((await db.execute(select(Application.user_id, func.count()).where(
        Application.user_id.in_(ids), Application.submitted_at.is_not(None)).group_by(Application.user_id))).all()) \
        if ids else {}
    return [AdminUserRow(id=u.id, email=u.email, is_active=u.is_active, email_verified=u.email_verified_at is not None,
                         created_at=u.created_at, last_login_at=u.last_login_at, jobs_found=found.get(u.id, 0),
                         applied=applied.get(u.id, 0)) for u in users]


class ActiveIn(BaseModel):
    is_active: bool


@router.patch("/users/{user_id}", summary="Activate or deactivate an account")
async def set_active(user_id: uuid.UUID, payload: ActiveIn, admin: AdminUser, db: DBSession,
                     request: Request) -> dict[str, Any]:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if user.id == admin.id and not payload.is_active:
        raise HTTPException(400, "You can't deactivate your own account")
    user.is_active = payload.is_active
    record_audit(db, action="admin.user_active", user_id=admin.id, entity_type="user", entity_id=user.id,
                 details={"is_active": payload.is_active}, request=request)
    await db.commit()
    return {"id": str(user.id), "is_active": user.is_active}


@router.get("/errors", summary="Recent problems: failed applications, searches and background tasks")
async def errors(_: AdminUser, db: DBSession, limit: int = Query(30, ge=1, le=200)) -> dict[str, Any]:
    failed_apps = (await db.execute(
        select(Application, User.email).join(User, User.id == Application.user_id)
        .where(or_(Application.status == ApplicationStatus.APPLICATION_FAILED, Application.error.is_not(None)))
        .order_by(Application.status_changed_at.desc()).limit(limit))).all()
    failed_runs = (await db.execute(
        select(DiscoveryRun, User.email).join(User, User.id == DiscoveryRun.user_id)
        .where(or_(DiscoveryRun.status == RunStatus.FAILED, DiscoveryRun.error.is_not(None),
                   DiscoveryRun.matching_error.is_not(None)))
        .order_by(DiscoveryRun.started_at.desc()).limit(limit))).all()
    failed_tasks = (await db.execute(
        select(SchedulerState, User.email).join(User, User.id == SchedulerState.user_id)
        .where(SchedulerState.last_status == "FAILED")
        .order_by(SchedulerState.last_finished_at.desc()).limit(limit))).all()
    return {
        "applications": [{"when": a.status_changed_at, "user": email, "company": a.company_name, "title": a.job_title,
                          "status": a.status, "error": a.error} for a, email in failed_apps],
        "searches": [{"when": r.started_at, "user": email, "status": r.status,
                      "error": r.error or r.matching_error} for r, email in failed_runs],
        "background_tasks": [{"when": t.last_finished_at, "user": email, "task": t.task, "error": t.last_message}
                             for t, email in failed_tasks],
    }
