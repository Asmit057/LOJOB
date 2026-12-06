"""Auto-apply runner: turn today's plan into applications and submit the ready ones.

1. sync_queue  - AUTO_APPLY (today) jobs become READY_TO_APPLY applications; NEEDS_APPROVAL jobs become
                 PENDING_APPROVAL. The plan is exactly what GET /automation/preview shows.
2. execute     - each READY_TO_APPLY application is re-checked (rules, limits, duplicates) right before it runs,
                 then sent through its channel. Each one is committed on its own, so one failure never affects others.

Outcome mapping (never "APPLIED" without evidence):
  confirmation page seen          -> APPLIED (PAGE)          | email accepted by your server -> APPLIED (EMAIL_SENT)
  submitted, no confirmation      -> NEEDS_REVIEW            | required question unanswered  -> NEEDS_INPUT
  CAPTCHA / login wall / no form  -> ASSISTED (you finish)   | validation or browser error   -> APPLICATION_FAILED
  dry-run mode                    -> stays READY_TO_APPLY, with a screenshot of the filled form
"""

import asyncio
import hashlib
import logging
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_engine.cover_letter import cover_letter_html
from app.ai_engine.provider import get_llm_provider
from app.apply_engine.answers import AnswerResolver, build_resolver, profile_facts
from app.apply_engine.email_apply import EmailDraft, SmtpAccess, compose, send
from app.apply_engine.form_engine import FormRunResult, apply_via_form, assist_via_form, run_in_own_loop
from app.automation.decision import Outcome
from app.automation.limits import get_usage, record_submission
from app.automation.service import decision_for, load_context, plan_queue
from app.core.config import get_settings
from app.database.models import CandidateProfile, EmailIntegration, Job, JobMatch, Resume, UserJobSettings
from app.database.models.applications import (
    Application,
    ApplicationLog,
    ApplicationMode,
    ApplicationStatus,
    ConfirmationType,
)
from app.database.models.enums import ApplyChannel, MatchStatus, ResumeMode
from app.jobs.cover_letters import ensure_cover_letter
from app.notifications.service import dispatch_email, notify_application_status
from app.resumes.generated import generate_for_job, render_pdf_bytes
from app.resumes.storage import StorageBackend, get_storage

log = logging.getLogger(__name__)

FormExecutor = Callable[[str, AnswerResolver, Path | None, bool], Awaitable[FormRunResult]]
EmailSender = Callable[[SmtpAccess, EmailDraft], str]
AssistExecutor = Callable[[str, AnswerResolver, Path | None, float], Awaitable[FormRunResult]]
_locks: dict[uuid.UUID, asyncio.Lock] = {}

MATCH_STATUS_FOR = {
    ApplicationStatus.PENDING_APPROVAL: MatchStatus.PENDING_APPROVAL,
    ApplicationStatus.READY_TO_APPLY: MatchStatus.READY_TO_APPLY,
    ApplicationStatus.NEEDS_INPUT: MatchStatus.READY_TO_APPLY,
    ApplicationStatus.NEEDS_REVIEW: MatchStatus.READY_TO_APPLY,     # keeps duplicate prevention active
    ApplicationStatus.ASSISTED: MatchStatus.READY_TO_APPLY,
    ApplicationStatus.APPLIED: MatchStatus.APPLIED,
    ApplicationStatus.APPLICATION_FAILED: MatchStatus.APPLICATION_FAILED,
    ApplicationStatus.CANCELLED: MatchStatus.DISMISSED,
}


async def default_form_executor(url: str, resolver: AnswerResolver, resume: Path | None, dry_run: bool) -> FormRunResult:
    s = get_settings()
    return await asyncio.to_thread(run_in_own_loop, lambda: apply_via_form(
        url, resolver, resume, dry_run=dry_run, headless=s.APPLY_HEADLESS, page_timeout=s.APPLY_PAGE_TIMEOUT_SECONDS,
        confirm_timeout=s.APPLY_CONFIRMATION_TIMEOUT_SECONDS))


async def default_assist_executor(url: str, resolver: AnswerResolver, resume: Path | None,
                                  wait_seconds: float) -> FormRunResult:
    return await asyncio.to_thread(run_in_own_loop, lambda: assist_via_form(
        url, resolver, resume, headless=False, wait_seconds=wait_seconds,
        page_timeout=get_settings().APPLY_PAGE_TIMEOUT_SECONDS))


def add_log(db: AsyncSession, app: Application, event: str, message: str, level: str = "INFO",
            details: dict[str, Any] | None = None) -> None:
    db.add(ApplicationLog(application_id=app.id, event=event, message=message, level=level, details=details or {}))


async def set_status(db: AsyncSession, app: Application, status: ApplicationStatus, message: str,
                     level: str = "INFO", *, actor: str = "system") -> None:
    """Change status, keep the job match in sync, log it, and notify you of system-driven changes."""
    app.status = status
    app.status_changed_at = datetime.now(UTC)
    match = await db.get(JobMatch, app.job_match_id) if app.job_match_id else None
    if match is not None and status in MATCH_STATUS_FOR:
        match.status = MATCH_STATUS_FOR[status]
    add_log(db, app, f"status.{status.value.lower()}", message, level, details={"actor": actor})
    if actor == "system":
        await notify_application_status(db, app, status, message)


def new_application(user_id: uuid.UUID, job: Job, match: JobMatch, status: ApplicationStatus,
                    mode: ApplicationMode, decision: dict[str, Any]) -> Application:
    return Application(
        user_id=user_id, job_id=job.id, job_match_id=match.id, status=status, mode=mode, channel=job.apply_channel,
        source_key=job.source_key, company_name=job.company_name, job_title=job.title, original_url=job.original_url,
        apply_url=job.apply_url or job.original_url, match_score=match.match_score, decision=decision,
        pending_questions=[], attempts=0,
    )


# ---------------------------------------------------------------- step 1: plan -> applications
async def sync_queue(db: AsyncSession, user_id: uuid.UUID) -> dict[str, int]:
    _, planned = await plan_queue(db, user_id)
    existing = set((await db.scalars(select(Application.job_id).where(Application.user_id == user_id))).all())
    created = {"ready": 0, "pending_approval": 0}
    for p in planned:
        if p.job.id in existing:
            continue
        if p.decision.outcome == Outcome.AUTO_APPLY and p.when == "today":
            app = new_application(user_id, p.job, p.match, ApplicationStatus.READY_TO_APPLY, ApplicationMode.AUTO,
                                  p.decision.as_dict())
            db.add(app)
            await db.flush()
            await set_status(db, app, ApplicationStatus.READY_TO_APPLY, "Queued automatically: " + p.decision.reasons[0])
            created["ready"] += 1
        elif p.decision.outcome == Outcome.NEEDS_APPROVAL:
            app = new_application(user_id, p.job, p.match, ApplicationStatus.PENDING_APPROVAL, ApplicationMode.AUTO,
                                  p.decision.as_dict())
            db.add(app)
            await db.flush()
            await set_status(db, app, ApplicationStatus.PENDING_APPROVAL,
                             "Waiting for your approval: " + "; ".join(p.decision.approval_reasons))
            created["pending_approval"] += 1
    await db.commit()
    return created


# ---------------------------------------------------------------- step 2: execute one application
async def _resume_file(db: AsyncSession, storage: StorageBackend, user_id: uuid.UUID,
                       workdir: Path) -> tuple[Resume, Path, bytes] | None:
    resume = await db.scalar(select(Resume).where(Resume.user_id == user_id, Resume.is_primary.is_(True)))
    if resume is None:
        return None
    content = await storage.load(resume.storage_key)
    if hashlib.sha256(content).hexdigest() != resume.sha256:
        raise RuntimeError("Stored resume failed its integrity check")
    path = workdir / resume.original_filename
    path.write_bytes(content)
    return resume, path, content


async def _prepare_cover_letter(db: AsyncSession, app: Application, job: Job, match: JobMatch | None,
                                settings_row: UserJobSettings | None, resolver: AnswerResolver, workdir: Path) -> None:
    """Give the resolver this job's details and (if enabled) its cover letter, as text and as a PDF file."""
    resolver.job = {"title": job.title, "company": job.company_name, "description": (job.description or "")[:6000]}
    if match is None or settings_row is None or not settings_row.cover_letter_enabled:
        return
    try:
        letter = await ensure_cover_letter(db, app.user_id, job, match, get_llm_provider())
    except Exception as exc:  # noqa: BLE001 - a cover letter is a bonus; never block the application
        add_log(db, app, "cover_letter.error", f"Cover letter not written: {type(exc).__name__}", "WARNING")
        return
    if letter is None:
        return
    resolver.cover_letter = letter.text
    add_log(db, app, "cover_letter.ready", f"Cover letter ready ({letter.method})", details={"notes": letter.notes})
    try:
        pdf = await render_pdf_bytes(cover_letter_html(letter.text))
        path = workdir / "Cover letter.pdf"
        path.write_bytes(pdf)
    except Exception:  # noqa: BLE001 - fall back to a text file
        path = workdir / "Cover letter.txt"
        path.write_text(letter.text, encoding="utf-8")
    resolver.cover_letter_file = path


async def _save_evidence(storage: StorageBackend, app: Application, data: bytes | None, ext: str = "png") -> None:
    if data:
        key = f"{app.user_id}/evidence/{app.id}-{app.attempts}.{ext}"
        await storage.save(key, data)
        app.evidence_key = key


async def execute_one(db: AsyncSession, app: Application, *, dry_run: bool, storage: StorageBackend,
                      form_executor: FormExecutor, email_sender: EmailSender) -> str:
    """Run a single READY_TO_APPLY application. Returns a short outcome label."""
    job = await db.get(Job, app.job_id)
    match = await db.get(JobMatch, app.job_match_id) if app.job_match_id else None
    if job is None or match is None:
        await set_status(db, app, ApplicationStatus.CANCELLED, "The job no longer exists")
        return "cancelled"
    ctx = await load_context(db, app.user_id)
    decision = decision_for(ctx, job, match)
    if decision.outcome == Outcome.BLOCKED:
        if ctx.settings.automation_paused:
            return "paused"
        await set_status(db, app, ApplicationStatus.CANCELLED, "Not submitted: " + "; ".join(decision.blockers))
        return "cancelled"
    if decision.outcome == Outcome.USER_ASSISTED:
        await set_status(db, app, ApplicationStatus.ASSISTED, decision.reasons[0])
        return "assisted"
    if decision.outcome == Outcome.NEEDS_APPROVAL and app.mode == ApplicationMode.AUTO:
        await set_status(db, app, ApplicationStatus.PENDING_APPROVAL,
                         "Your rules now require approval: " + "; ".join(decision.approval_reasons))
        return "needs_approval"

    usage = await get_usage(db, ctx.settings)
    if not dry_run and usage.remaining <= 0:
        return "limit_reached"
    company_left = usage.company_remaining(job.company_name)
    if not dry_run and company_left is not None and company_left <= 0:
        return "company_limit"

    app.attempts += 1
    app.last_attempt_at = datetime.now(UTC)
    resolver = await build_resolver(db, app.user_id)
    with tempfile.TemporaryDirectory(prefix="autoapply-") as tmp:
        resume_info = await _resume_file(db, storage, app.user_id, Path(tmp))
        if resume_info is None:
            await set_status(db, app, ApplicationStatus.APPLICATION_FAILED, "No resume uploaded", "ERROR")
            return "failed"
        resume, resume_path, resume_bytes = resume_info
        app.resume_id, app.resume_sha256 = resume.id, resume.sha256
        file_name, file_type = resume.original_filename, resume.content_type
        app.generated_resume_id = None
        if ctx.settings.resume_mode == ResumeMode.SAME_RESUME:
            app.resume_note = "Original resume, sent exactly as uploaded"
        else:
            try:
                tailored = await generate_for_job(db, storage, app.user_id, job, application_id=app.id)
                resume_bytes = await storage.load(tailored.storage_key)
                resume_path = Path(tmp) / tailored.filename
                resume_path.write_bytes(resume_bytes)
                file_name, file_type = tailored.filename, tailored.content_type
                app.generated_resume_id, app.resume_sha256 = tailored.id, tailored.sha256
                app.resume_note = ("Tailored resume (from your verified profile only): "
                                   + "; ".join(tailored.changes[:3]))
            except Exception as exc:  # noqa: BLE001 - tailoring is best-effort; the original always works
                app.resume_note = f"Tailoring not possible ({exc}); your original resume was used unchanged"
        add_log(db, app, "resume.selected", app.resume_note, details={"sha256": app.resume_sha256})
        await _prepare_cover_letter(db, app, job, match, ctx.settings, resolver, Path(tmp))

        if app.channel == ApplyChannel.EMAIL:
            return await _execute_email(db, app, job, match, ctx.settings, file_name, file_type, resume_bytes,
                                        dry_run=dry_run, storage=storage, email_sender=email_sender,
                                        cover_letter=resolver.cover_letter)

        url = app.apply_url or app.original_url
        add_log(db, app, "browser.start", f"{'Dry run' if dry_run else 'Applying'} via {url}")
        result = await form_executor(url, resolver, resume_path, dry_run)

    for step in result.steps:
        add_log(db, app, "browser.step", step)
    if result.resolution is not None:
        app.answers = [{"label": f.label, "value": f.value, "source": f.source} for f in result.resolution.fills]
    await _save_evidence(storage, app, result.screenshot)
    return await _record_form_result(db, app, job, ctx.settings, result)


async def _record_form_result(db: AsyncSession, app: Application, job: Job, settings_row: UserJobSettings,
                              result: FormRunResult) -> str:
    o = result.outcome
    if o == "DRY_RUN_FILLED":
        app.dry_run_at = datetime.now(UTC)
        add_log(db, app, "dry_run", result.message + " (screenshot saved)")
        return "dry_run"
    if o == "SUBMITTED_CONFIRMED":
        app.confirmation_type, app.confirmation_text = ConfirmationType.PAGE, result.confirmation_text
        app.submitted_at, app.error = datetime.now(UTC), None
        await record_submission(db, settings_row, job.company_name, automatic=app.mode == ApplicationMode.AUTO)
        await set_status(db, app, ApplicationStatus.APPLIED, "Submitted and confirmed by the site")
        return "applied"
    if o == "SUBMITTED_UNCONFIRMED":
        app.submitted_at = datetime.now(UTC)
        await record_submission(db, settings_row, job.company_name, automatic=app.mode == ApplicationMode.AUTO)
        await set_status(db, app, ApplicationStatus.NEEDS_REVIEW, result.message, "WARNING")
        return "needs_review"
    if o == "NEEDS_INPUT":
        app.pending_questions = [q.as_dict() for q in result.resolution.pending] if result.resolution else []
        await set_status(db, app, ApplicationStatus.NEEDS_INPUT, result.message, "WARNING")
        return "needs_input"
    if o in ("BLOCKED_CAPTCHA", "BLOCKED_LOGIN", "NO_FORM"):
        app.error = result.message
        app.pending_questions = []          # you finish it on the site; earlier questions no longer apply
        await set_status(db, app, ApplicationStatus.ASSISTED,
                         f"{result.message}. Automation stopped; open the original listing to finish.", "WARNING")
        return "assisted"
    app.error = result.message
    await set_status(db, app, ApplicationStatus.APPLICATION_FAILED, result.message, "ERROR")
    return "failed"


async def _execute_email(db: AsyncSession, app: Application, job: Job, match: JobMatch, settings_row: UserJobSettings,
                         file_name: str, file_type: str, resume_bytes: bytes, *, dry_run: bool,
                         storage: StorageBackend, email_sender: EmailSender, cover_letter: str | None = None) -> str:
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == app.user_id))
    integration = await db.scalar(select(EmailIntegration).where(EmailIntegration.user_id == app.user_id))
    if not job.apply_email:
        await set_status(db, app, ApplicationStatus.ASSISTED, "No application email address found")
        return "assisted"
    facts = profile_facts(profile) if profile else {}
    from_addr = integration.username if integration else facts.get("email", "")
    draft = compose(to=job.apply_email, job_title=job.title, company=job.company_name, facts=facts,
                    matched_skills=list(match.matched_skills or []), from_addr=from_addr,
                    resume_name=file_name, resume_type=file_type, resume_bytes=resume_bytes, body=cover_letter)
    app.answers = [{"label": "Email to", "value": draft.to, "source": "job"},
                   {"label": "Subject", "value": draft.subject, "source": "template"},
                   {"label": "Body", "value": draft.body,
                    "source": "cover letter" if cover_letter else "verified profile"}]
    await _save_evidence(storage, app, draft.body.encode("utf-8"), ext="txt")
    if dry_run:
        app.dry_run_at = datetime.now(UTC)
        add_log(db, app, "dry_run", f"Dry run: email to {draft.to} prepared, NOT sent")
        return "dry_run"
    if integration is None or not integration.send_enabled or not integration.smtp_host:
        await set_status(db, app, ApplicationStatus.ASSISTED, "Email sending isn't set up: the email is prepared, "
                         "send it yourself (or enable sending in your email integration)", "WARNING")
        return "assisted"
    access = SmtpAccess(host=integration.smtp_host, port=integration.smtp_port, security=integration.smtp_security,
                        username=integration.username, password=integration.password)
    try:
        message_id = await asyncio.to_thread(email_sender, access, draft)
    except Exception as exc:  # noqa: BLE001 - any SMTP failure
        app.error = f"Email not sent: {type(exc).__name__}"
        await set_status(db, app, ApplicationStatus.APPLICATION_FAILED, app.error, "ERROR")
        return "failed"
    app.confirmation_type = ConfirmationType.EMAIL_SENT
    app.confirmation_text = f"Accepted by {integration.smtp_host} (Message-ID {message_id}); no employer reply yet"
    app.submitted_at = datetime.now(UTC)
    await record_submission(db, settings_row, job.company_name, automatic=app.mode == ApplicationMode.AUTO)
    await set_status(db, app, ApplicationStatus.APPLIED, f"Application email sent to {draft.to}")
    return "applied"


# ---------------------------------------------------------------- assisted browser (you submit)
async def assist_one(session_factory: async_sessionmaker[AsyncSession], app_id: uuid.UUID, *,
                     assist_executor: AssistExecutor, storage: StorageBackend, wait_seconds: float) -> str:
    """Open a pre-filled browser window for an ASSISTED application; record it if the site confirms."""
    async with session_factory() as db:
        app = await db.get(Application, app_id)
        if app is None:
            return "missing"
        resolver = await build_resolver(db, app.user_id)
        settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == app.user_id))
        job = await db.get(Job, app.job_id)
        match = await db.get(JobMatch, app.job_match_id) if app.job_match_id else None
        with tempfile.TemporaryDirectory(prefix="autoapply-") as tmp:
            resume_info = await _resume_file(db, storage, app.user_id, Path(tmp))
            resume_path = resume_info[1] if resume_info else None
            if resume_info:
                app.resume_id, app.resume_sha256 = resume_info[0].id, resume_info[0].sha256
            if job is not None:
                await _prepare_cover_letter(db, app, job, match, settings_row, resolver, Path(tmp))
            add_log(db, app, "assist.open", "Opened a pre-filled browser window: complete any CAPTCHA and submit it "
                                            "yourself")
            await db.commit()
            result = await assist_executor(app.apply_url or app.original_url, resolver, resume_path, wait_seconds)
        app = await db.get(Application, app_id)
        assert app is not None
        for step in result.steps:
            add_log(db, app, "assist.step", step)
        if result.resolution is not None:
            app.answers = [{"label": f.label, "value": f.value, "source": f.source} for f in result.resolution.fills]
        await _save_evidence(storage, app, result.screenshot)
        if result.outcome == "SUBMITTED_CONFIRMED":
            app.mode = ApplicationMode.ASSISTED
            app.confirmation_type, app.confirmation_text = ConfirmationType.PAGE, result.confirmation_text
            app.submitted_at = datetime.now(UTC)
            if settings_row is not None and job is not None:
                await record_submission(db, settings_row, job.company_name, automatic=False)
            await set_status(db, app, ApplicationStatus.APPLIED, "You submitted it in the assisted window; the site "
                                                                 "confirmed")
            outcome = "applied"
        else:
            add_log(db, app, "assist.end", result.message, "WARNING")
            outcome = "not_confirmed"
        await db.commit()
        await dispatch_email(db, app.user_id)
        await db.commit()
        return outcome


# ---------------------------------------------------------------- the run
async def run_queue(
    session_factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    *,
    dry_run: bool | None = None,
    max_items: int | None = None,
    application_ids: list[uuid.UUID] | None = None,
    form_executor: FormExecutor | None = None,
    email_sender: EmailSender | None = None,
    storage: StorageBackend | None = None,
) -> dict[str, Any]:
    lock = _locks.setdefault(user_id, asyncio.Lock())
    if lock.locked():
        raise RuntimeError("An auto-apply run is already in progress")
    async with lock:
        storage = storage or get_storage()
        form_executor = form_executor or default_form_executor
        email_sender = email_sender or send
        async with session_factory() as db:
            settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
            assert settings_row is not None
            effective_dry = settings_row.dry_run_mode if dry_run is None else dry_run
            created = await sync_queue(db, user_id) if application_ids is None else {"ready": 0, "pending_approval": 0}
            stmt = select(Application.id).where(Application.user_id == user_id,
                                                Application.status == ApplicationStatus.READY_TO_APPLY)
            if application_ids:
                stmt = stmt.where(Application.id.in_(application_ids))
            ids = list((await db.scalars(stmt.order_by((Application.mode == ApplicationMode.APPROVED).desc(),
                                                       Application.match_score.desc().nulls_last()))).all())
        limit = max_items or get_settings().APPLY_MAX_PER_RUN
        results: dict[str, int] = {}
        processed: list[dict[str, Any]] = []
        for app_id in ids[:limit]:
            async with session_factory() as db:
                app = await db.get(Application, app_id)
                if app is None or app.status != ApplicationStatus.READY_TO_APPLY:
                    continue
                try:
                    outcome = await execute_one(db, app, dry_run=effective_dry, storage=storage,
                                                form_executor=form_executor, email_sender=email_sender)
                except Exception as exc:  # noqa: BLE001 - one application never breaks the run
                    log.exception("Application %s failed", app_id)
                    await db.rollback()
                    app = await db.get(Application, app_id)
                    assert app is not None
                    app.error = f"{type(exc).__name__}: {exc}"[:2000]
                    await set_status(db, app, ApplicationStatus.APPLICATION_FAILED, app.error, "ERROR")
                    outcome = "failed"
                await db.commit()
                results[outcome] = results.get(outcome, 0) + 1
                processed.append({"application_id": app.id, "company": app.company_name, "title": app.job_title,
                                  "outcome": outcome, "status": app.status})
                if outcome in ("paused", "limit_reached"):
                    break
        async with session_factory() as db:
            emailed = await dispatch_email(db, user_id)
            await db.commit()
        alerts: dict[str, Any] = {}
        if not effective_dry and any(k in results for k in ("assisted", "needs_input", "failed")):
            async with session_factory() as db:
                try:
                    from app.notifications.job_alerts import send_job_alerts

                    alerts = await send_job_alerts(db, user_id, llm=get_llm_provider())
                    await db.commit()
                except Exception:  # noqa: BLE001 - alerts never break a run
                    log.exception("Job alert after apply run failed")
        return {"dry_run": effective_dry, "alerts": alerts, "queued": created, "results": results, "processed": processed,
                "notifications": emailed}
