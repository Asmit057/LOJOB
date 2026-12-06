"""Applications: run the auto-apply queue, approve/reject, answer questions, user-assisted flow, evidence."""

import asyncio
import uuid
from datetime import UTC, date, datetime, time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.answers.service import normalize_question
from app.applications.schemas import (
    AnswerSubmission,
    ApplicationDetail,
    ApplicationLogOut,
    ApplicationOut,
    ApplicationPage,
    ApplyRequest,
    AssistKit,
    RunResult,
)
from app.apply_engine import runner
from app.apply_engine.answers import profile_facts
from app.automation.decision import Outcome
from app.automation.service import decision_for, load_context
from app.core.audit import record_audit
from app.core.config import get_settings
from app.core.dependencies import CurrentUser, DBSession
from app.database.models import AnswerBankEntry, CandidateProfile, Job, JobMatch, Resume, UserJobSettings
from app.database.models.applications import (
    Application,
    ApplicationLog,
    ApplicationMode,
    ApplicationStatus,
    ConfirmationType,
)
from app.database.models.enums import AnswerSource, ApplyChannel
from app.database.session import get_session_factory
from app.resumes.storage import StorageBackend, get_storage

router = APIRouter(tags=["Applications"])
SessionFactory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Storage = Annotated[StorageBackend, Depends(get_storage)]


def get_form_executor() -> runner.FormExecutor:
    return runner.default_form_executor


def get_email_sender() -> runner.EmailSender:
    return runner.send


def get_assist_executor() -> runner.AssistExecutor:
    return runner.default_assist_executor


FormExec = Annotated[Any, Depends(get_form_executor)]
AssistExec = Annotated[Any, Depends(get_assist_executor)]
_background: set[Any] = set()
EmailSend = Annotated[Any, Depends(get_email_sender)]


async def _get_app(db: AsyncSession, user_id: uuid.UUID, app_id: uuid.UUID) -> Application:
    app = await db.scalar(select(Application).where(Application.id == app_id, Application.user_id == user_id))
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    return app


async def _detail(db: AsyncSession, app: Application) -> ApplicationDetail:
    logs = (await db.scalars(select(ApplicationLog).where(ApplicationLog.application_id == app.id)
                             .order_by(ApplicationLog.created_at))).all()
    data = ApplicationOut.model_validate(app).model_dump()
    return ApplicationDetail(
        **data, apply_url=app.apply_url, resume_id=app.resume_id, resume_sha256=app.resume_sha256,
        resume_note=app.resume_note, generated_resume_id=app.generated_resume_id, decision=app.decision,
        answers=app.answers,
        pending_questions=app.pending_questions,
        confirmation_text=app.confirmation_text, has_evidence=app.evidence_key is not None,
        status_changed_at=app.status_changed_at, interview_at=app.interview_at, notes=app.notes,
        suggested_status=app.suggested_status, suggestion_reason=app.suggestion_reason,
        logs=[ApplicationLogOut.model_validate(entry) for entry in logs],
    )


async def _run(session_factory: Any, user_id: uuid.UUID, form_exec: Any, email_send: Any, storage: StorageBackend,
               **kw: Any) -> dict[str, Any]:
    try:
        return await runner.run_queue(session_factory, user_id, form_executor=form_exec, email_sender=email_send,
                                      storage=storage, **kw)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.post("/applications/run", response_model=RunResult,
             summary="Queue today's matches and submit the ready ones (dry-run mode by default)")
async def run_now(user: CurrentUser, db: DBSession, session_factory: SessionFactory, storage: Storage,
                  form_exec: FormExec, email_send: EmailSend, request: Request,
                  dry_run: bool | None = Query(None, description="Omit to use your dry_run_mode setting"),
                  max_items: int | None = Query(None, ge=1, le=100)) -> Any:
    s = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user.id))
    if dry_run is False and s is not None and s.dry_run_mode:
        raise HTTPException(status.HTTP_409_CONFLICT, "dry_run_mode is on in your settings: switch it off there "
                                                      "first to submit real applications")
    record_audit(db, action="applications.run", user_id=user.id, details={"dry_run": dry_run}, request=request)
    await db.commit()
    return await _run(session_factory, user.id, form_exec, email_send, storage, dry_run=dry_run, max_items=max_items)


@router.get("/applications", response_model=ApplicationPage)
async def list_applications(
    user: CurrentUser, db: DBSession,
    status_: ApplicationStatus | None = Query(None, alias="status"),
    channel: ApplyChannel | None = None,
    mode: ApplicationMode | None = None,
    company: str | None = Query(None, max_length=200),
    role: str | None = Query(None, max_length=200),
    location: str | None = Query(None, max_length=200),
    source: str | None = Query(None, max_length=50),
    date_from: date | None = None,
    date_to: date | None = None,
    confirmed: bool | None = Query(None, description="true = confirmed by the system, false = reported by you"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> ApplicationPage:
    stmt = select(Application).where(Application.user_id == user.id)
    if status_ is not None:
        stmt = stmt.where(Application.status == status_)
    if channel is not None:
        stmt = stmt.where(Application.channel == channel)
    if mode is not None:
        stmt = stmt.where(Application.mode == mode)
    if company:
        stmt = stmt.where(func.lower(Application.company_name).like(f"%{company.lower()}%"))
    if role:
        stmt = stmt.where(func.lower(Application.job_title).like(f"%{role.lower()}%"))
    if source:
        stmt = stmt.where(Application.source_key == source)
    if location:
        stmt = stmt.join(Job, Job.id == Application.job_id).where(
            func.lower(Job.location).like(f"%{location.lower()}%"))
    if date_from:
        stmt = stmt.where(Application.created_at >= datetime.combine(date_from, time.min, UTC))
    if date_to:
        stmt = stmt.where(Application.created_at <= datetime.combine(date_to, time.max, UTC))
    if confirmed is True:
        stmt = stmt.where(Application.confirmation_type.in_((ConfirmationType.PAGE, ConfirmationType.EMAIL_SENT)))
    elif confirmed is False:
        stmt = stmt.where(Application.confirmation_type == ConfirmationType.MANUAL)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = (await db.scalars(stmt.order_by(Application.updated_at.desc()).limit(limit).offset(offset))).all()
    return ApplicationPage(total=total, items=[ApplicationOut.model_validate(a) for a in rows])


@router.get("/applications/{app_id}", response_model=ApplicationDetail)
async def get_application(app_id: uuid.UUID, user: CurrentUser, db: DBSession) -> ApplicationDetail:
    return await _detail(db, await _get_app(db, user.id, app_id))


@router.get("/applications/{app_id}/evidence", summary="Screenshot (forms) or prepared email (email apply)")
async def evidence(app_id: uuid.UUID, user: CurrentUser, db: DBSession, storage: Storage) -> Response:
    app = await _get_app(db, user.id, app_id)
    if not app.evidence_key:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No evidence recorded")
    data = await storage.load(app.evidence_key)
    media = "image/png" if app.evidence_key.endswith(".png") else "text/plain; charset=utf-8"
    return Response(content=data, media_type=media)


@router.post("/applications/{app_id}/approve", response_model=ApplicationDetail,
             summary="Approve a pending (or failed) application; optionally run it now")
async def approve(app_id: uuid.UUID, user: CurrentUser, db: DBSession, session_factory: SessionFactory,
                  storage: Storage, form_exec: FormExec, email_send: EmailSend, request: Request,
                  run_now: bool = False) -> ApplicationDetail:
    app = await _get_app(db, user.id, app_id)
    if app.status not in (ApplicationStatus.PENDING_APPROVAL, ApplicationStatus.APPLICATION_FAILED):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot approve an application that is {app.status}")
    app.mode = ApplicationMode.APPROVED
    await runner.set_status(db, app, ApplicationStatus.READY_TO_APPLY, "Approved by you", actor="user")
    record_audit(db, action="applications.approve", user_id=user.id, entity_type="application", entity_id=app.id,
                 request=request)
    await db.commit()
    if run_now:
        await _run(session_factory, user.id, form_exec, email_send, storage, application_ids=[app.id])
        await db.refresh(app)
    return await _detail(db, app)


@router.post("/applications/{app_id}/reject", response_model=ApplicationDetail, summary="Don't apply to this job")
async def reject(app_id: uuid.UUID, user: CurrentUser, db: DBSession, request: Request) -> ApplicationDetail:
    app = await _get_app(db, user.id, app_id)
    if app.status in (ApplicationStatus.APPLIED, ApplicationStatus.SUBMITTING):
        raise HTTPException(status.HTTP_409_CONFLICT, "This application was already submitted")
    await runner.set_status(db, app, ApplicationStatus.CANCELLED, "Rejected by you", actor="user")
    record_audit(db, action="applications.reject", user_id=user.id, entity_type="application", entity_id=app.id,
                 request=request)
    await db.commit()
    return await _detail(db, app)


@router.post("/applications/{app_id}/answers", response_model=ApplicationDetail,
             summary="Answer the questions an application paused on (saved to your Answer Bank for next time)")
async def answer(app_id: uuid.UUID, payload: AnswerSubmission, user: CurrentUser, db: DBSession,
                 request: Request) -> ApplicationDetail:
    app = await _get_app(db, user.id, app_id)
    if app.status != ApplicationStatus.NEEDS_INPUT:
        raise HTTPException(status.HTTP_409_CONFLICT, "This application isn't waiting for answers")
    pending = {q["key"]: q for q in app.pending_questions}
    unknown = set(payload.answers) - set(pending)
    missing = set(pending) - set(payload.answers)
    if unknown or missing:
        raise HTTPException(422, {"message": "Answer exactly the pending questions",
                                  "unknown": sorted(unknown), "missing": sorted(missing)})
    for key, value in payload.answers.items():
        value = value.strip()
        if not value:
            raise HTTPException(422, f"Answer for '{pending[key]['label']}' is empty")
        question = pending[key]["label"][:500]
        normalized = normalize_question(question)
        entry = await db.scalar(select(AnswerBankEntry).where(AnswerBankEntry.user_id == user.id,
                                                              AnswerBankEntry.normalized_question == normalized))
        if entry is None:
            db.add(AnswerBankEntry(user_id=user.id, question=question, normalized_question=normalized, answer=value,
                                   source=AnswerSource.APPLICATION_PROMPT, is_verified=True))
        else:
            entry.answer, entry.is_verified = value, True
    app.pending_questions = []
    await runner.set_status(db, app, ApplicationStatus.READY_TO_APPLY,
                            f"You answered {len(payload.answers)} question(s); ready to retry", actor="user")
    record_audit(db, action="applications.answer", user_id=user.id, entity_type="application", entity_id=app.id,
                 details={"questions": len(payload.answers)}, request=request)
    await db.commit()
    return await _detail(db, app)


@router.get("/applications/{app_id}/kit", response_model=AssistKit,
            summary="Everything you need to apply yourself (verified details, answers, resume link)")
async def assist_kit(app_id: uuid.UUID, user: CurrentUser, db: DBSession) -> AssistKit:
    app = await _get_app(db, user.id, app_id)
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))
    resume_id = app.resume_id or await db.scalar(select(Resume.id).where(Resume.user_id == user.id,
                                                                         Resume.is_primary.is_(True)))
    bank = (await db.scalars(select(AnswerBankEntry).where(AnswerBankEntry.user_id == user.id,
                                                           AnswerBankEntry.is_verified.is_(True)))).all()
    return AssistKit(
        application_id=app.id, original_url=app.original_url, apply_url=app.apply_url,
        resume_download=f"/api/v1/resumes/{resume_id}/download" if resume_id else None,
        profile=profile_facts(profile) if profile else {},
        answers=[{"question": b.question, "answer": b.answer} for b in bank],
        prepared=app.answers if app.channel == ApplyChannel.EMAIL else None,
        next_step="Open the original listing, apply with these details, then call "
                  f"POST /api/v1/applications/{app.id}/mark-submitted",
    )


@router.post("/applications/{app_id}/assist-browser", response_model=ApplicationDetail,
             status_code=status.HTTP_202_ACCEPTED,
             summary="Open a pre-filled browser window: you solve any CAPTCHA and click submit yourself")
async def assist_browser(app_id: uuid.UUID, user: CurrentUser, db: DBSession, session_factory: SessionFactory,
                         storage: Storage, assist_exec: AssistExec, request: Request,
                         wait: bool = Query(False, description="Block until you finish (or time runs out)"),
                         minutes: float | None = Query(None, gt=0, le=120)) -> ApplicationDetail:
    settings = get_settings()
    if not settings.APPLY_ALLOW_ASSISTED_BROWSER:
        raise HTTPException(status.HTTP_409_CONFLICT, "Assisted browser windows aren't available on this server; "
                                                      "use the kit and apply in your own browser")
    app = await _get_app(db, user.id, app_id)
    if app.status not in (ApplicationStatus.ASSISTED, ApplicationStatus.NEEDS_INPUT, ApplicationStatus.NEEDS_REVIEW,
                          ApplicationStatus.APPLICATION_FAILED):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Not available for a {app.status} application")
    if app.status != ApplicationStatus.ASSISTED:
        await runner.set_status(db, app, ApplicationStatus.ASSISTED, "Switched to assisted mode by you", actor="user")
    record_audit(db, action="applications.assist_browser", user_id=user.id, entity_type="application",
                 entity_id=app.id, request=request)
    await db.commit()
    work = runner.assist_one(session_factory, app.id, assist_executor=assist_exec, storage=storage,
                             wait_seconds=(minutes or settings.APPLY_ASSIST_WAIT_MINUTES) * 60)
    if wait:
        await work
        await db.refresh(app)
    else:
        task = asyncio.create_task(work)
        _background.add(task)
        task.add_done_callback(_background.discard)
    return await _detail(db, app)


@router.post("/applications/{app_id}/mark-submitted", response_model=ApplicationDetail,
             summary="Confirm that you submitted this application yourself")
async def mark_submitted(app_id: uuid.UUID, user: CurrentUser, db: DBSession, request: Request) -> ApplicationDetail:
    app = await _get_app(db, user.id, app_id)
    if app.status not in (ApplicationStatus.ASSISTED, ApplicationStatus.NEEDS_REVIEW, ApplicationStatus.NEEDS_INPUT,
                          ApplicationStatus.PENDING_APPROVAL, ApplicationStatus.APPLICATION_FAILED):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Cannot mark a {app.status} application as submitted")
    app.confirmation_type = ConfirmationType.MANUAL
    app.confirmation_text = f"Reported as submitted by you on {datetime.now(UTC):%Y-%m-%d %H:%M} UTC"
    app.submitted_at = app.submitted_at or datetime.now(UTC)
    await runner.set_status(db, app, ApplicationStatus.APPLIED, "You confirmed you submitted it", actor="user")
    record_audit(db, action="applications.mark_submitted", user_id=user.id, entity_type="application",
                 entity_id=app.id, request=request)
    await db.commit()
    return await _detail(db, app)


@router.post("/jobs/{job_id}/apply", response_model=ApplicationDetail, status_code=status.HTTP_201_CREATED,
             tags=["Applications", "Job Discovery & Matching"],
             summary="Apply to this job: automatically where permitted, otherwise a user-assisted kit")
async def apply_to_job(job_id: uuid.UUID, payload: ApplyRequest, user: CurrentUser, db: DBSession,
                       session_factory: SessionFactory, storage: Storage, form_exec: FormExec, email_send: EmailSend,
                       request: Request) -> ApplicationDetail:
    row = (await db.execute(select(Job, JobMatch).join(JobMatch, JobMatch.job_id == Job.id)
                            .where(Job.id == job_id, JobMatch.user_id == user.id))).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    job, match = row
    if await db.scalar(select(Application.id).where(Application.user_id == user.id, Application.job_id == job.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "You already have an application for this job")
    ctx = await load_context(db, user.id)
    decision = decision_for(ctx, job, match, user_chose=True)
    if decision.outcome == Outcome.BLOCKED:
        raise HTTPException(status.HTTP_409_CONFLICT, {"message": "Can't apply", "reasons": decision.blockers})
    assisted = decision.outcome == Outcome.USER_ASSISTED
    app = runner.new_application(user.id, job, match,
                                 ApplicationStatus.ASSISTED if assisted else ApplicationStatus.READY_TO_APPLY,
                                 ApplicationMode.ASSISTED if assisted else ApplicationMode.APPROVED, decision.as_dict())
    db.add(app)
    await db.flush()
    await runner.set_status(db, app, app.status, decision.reasons[0] if assisted else "You chose to apply",
                            actor="user")
    record_audit(db, action="applications.create", user_id=user.id, entity_type="application", entity_id=app.id,
                 details={"assisted": assisted}, request=request)
    await db.commit()
    if payload.run_now and not assisted:
        await _run(session_factory, user.id, form_exec, email_send, storage, application_ids=[app.id])
        await db.refresh(app)
    return await _detail(db, app)
