"""Notifications: always in-app; emailed in one grouped message per batch when a mailer is available.

Mailer: a system SMTP account (NOTIFY_SMTP_*), otherwise your own email integration if sending is enabled.
Emails go to your account email. Nothing here ever emails anyone else.
"""

import asyncio
import smtplib
import ssl
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.automation.limits import local_today
from app.core.config import get_settings
from app.database.models import (
    EmailIntegration,
    Job,
    JobMatch,
    Notification,
    NotificationType,
    User,
    UserJobSettings,
)
from app.database.models.applications import Application, ApplicationStatus

EMAIL_LOOKBACK = timedelta(days=2)   # never email stale notifications
ACTION_STATUSES = (ApplicationStatus.PENDING_APPROVAL, ApplicationStatus.NEEDS_INPUT, ApplicationStatus.ASSISTED,
                   ApplicationStatus.NEEDS_REVIEW)


async def notify(db: AsyncSession, user_id: uuid.UUID, type_: NotificationType, title: str, body: str, *,
                 data: dict[str, Any] | None = None, dedup_key: str | None = None) -> Notification | None:
    """Create a notification. With a dedup_key the same event never notifies twice."""
    if dedup_key and await db.scalar(select(Notification.id).where(Notification.user_id == user_id,
                                                                     Notification.dedup_key == dedup_key)):
        return None
    note = Notification(user_id=user_id, type=type_, title=title[:300], body=body, data=data or {},
                        dedup_key=dedup_key)
    try:
        async with db.begin_nested():
            db.add(note)
    except IntegrityError:  # concurrent duplicate
        return None
    return note


# ---------------------------------------------------------------- email delivery
Mailer = Callable[[str, str, str], None]   # (to, subject, body) -> None, raises on failure


def _smtp_send(host: str, port: int, security: str, username: str | None, password: str | None, from_addr: str,
               to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = from_addr, to, subject
    msg.set_content(body)
    context = ssl.create_default_context()
    if security == "STARTTLS":
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls(context=context)
            if username:
                server.login(username, password or "")
            server.send_message(msg)
    else:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as server:
            if username:
                server.login(username, password or "")
            server.send_message(msg)


async def resolve_mailer(db: AsyncSession, user_id: uuid.UUID) -> Mailer | None:
    s = get_settings()
    if s.NOTIFY_SMTP_HOST:
        from_addr = s.NOTIFY_FROM_ADDRESS or s.NOTIFY_SMTP_USERNAME or "noreply@localhost"
        return lambda to, subject, body: _smtp_send(s.NOTIFY_SMTP_HOST, s.NOTIFY_SMTP_PORT, s.NOTIFY_SMTP_SECURITY,
                                                     s.NOTIFY_SMTP_USERNAME, s.NOTIFY_SMTP_PASSWORD, from_addr, to,
                                                     subject, body)
    integ = await db.scalar(select(EmailIntegration).where(EmailIntegration.user_id == user_id))
    if integ and integ.send_enabled and integ.smtp_host:
        return lambda to, subject, body: _smtp_send(integ.smtp_host, integ.smtp_port, integ.smtp_security,
                                                     integ.username, integ.password, integ.username, to, subject, body)
    return None


_mailer_override: Mailer | None = None   # tests


def set_mailer_override(mailer: Mailer | None) -> None:
    global _mailer_override
    _mailer_override = mailer


async def dispatch_email(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Deliver new notifications: one grouped email, plus WhatsApp for the types you chose (e.g. "You applied")."""
    result = await _dispatch_email_only(db, user_id)
    result["whatsapp"] = await dispatch_whatsapp(db, user_id)
    return result


DEFAULT_WHATSAPP_TYPES = ["APPLICATION_SUBMITTED", "INTERVIEW"]


async def dispatch_whatsapp(db: AsyncSession, user_id: uuid.UUID) -> str:
    """Send not-yet-sent notifications of your chosen types to your WhatsApp, as one message."""
    from app.database.models import WhatsAppIntegration
    from app.notifications.whatsapp import WhatsAppError, send_whatsapp

    wa = await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user_id))
    if wa is None or not wa.enabled:
        return "NOT_CONFIGURED"
    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    prefs = dict(settings_row.notification_settings or {}) if settings_row else {}
    types = set(prefs.get("whatsapp_types", DEFAULT_WHATSAPP_TYPES))
    if not types:
        return "DISABLED"
    since = datetime.now(UTC) - EMAIL_LOOKBACK
    pending = [n for n in (await db.scalars(select(Notification).where(
        Notification.user_id == user_id, Notification.created_at >= since, Notification.type.in_(types))
        .order_by(Notification.created_at))).all() if "whatsapp" not in (n.data or {})]
    if not pending:
        return "NOTHING_TO_SEND"
    lines = ["*LOJOB*"] + [f"- {n.body if n.type == NotificationType.APPLICATION_SUBMITTED else n.title}"
                           for n in pending[:15]]
    if len(pending) > 15:
        lines.append(f"...and {len(pending) - 15} more in LOJOB")
    try:
        await send_whatsapp(wa.phone, wa.api_key, "\n".join(lines))
        status_, wa.last_sent_at, wa.last_error = "SENT", datetime.now(UTC), None
    except WhatsAppError as exc:
        status_, wa.last_error = "FAILED", str(exc)[:500]
    for n in pending:
        n.data = {**(n.data or {}), "whatsapp": status_}
    return status_


async def _dispatch_email_only(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Send all not-yet-emailed notifications as one email (respecting your notification settings)."""
    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    prefs = dict(settings_row.notification_settings or {}) if settings_row else {}
    since = datetime.now(UTC) - EMAIL_LOOKBACK
    pending = (await db.scalars(select(Notification).where(
        Notification.user_id == user_id, Notification.emailed_at.is_(None), Notification.email_status.is_(None),
        Notification.created_at >= since).order_by(Notification.created_at))).all()
    if not pending:
        return {"sent": 0, "status": "NOTHING_TO_SEND"}

    wanted_types = set(prefs.get("email_types") or [])
    to_send = [n for n in pending if prefs.get("email_enabled", True) and n.type in wanted_types]
    for n in pending:
        if n not in to_send:
            n.email_status = "DISABLED"
    if not to_send:
        return {"sent": 0, "status": "DISABLED"}

    mailer = _mailer_override or await resolve_mailer(db, user_id)
    if mailer is None:
        for n in to_send:
            n.email_status = "NOT_CONFIGURED"
        return {"sent": 0, "status": "NOT_CONFIGURED"}

    user = await db.get(User, user_id)
    assert user is not None
    subject = (f"LOJOB: {to_send[0].title}" if len(to_send) == 1 else f"LOJOB: {len(to_send)} updates")
    body = "\n\n".join(f"[{n.type.replace('_', ' ').title()}] {n.title}\n{n.body}" for n in to_send)
    body += "\n\n--\nYou receive this because notifications are on in your LOJOB settings."
    try:
        await asyncio.to_thread(mailer, user.email, subject, body)
    except Exception as exc:  # noqa: BLE001
        for n in to_send:
            n.email_status = "FAILED"
        return {"sent": 0, "status": "FAILED", "error": type(exc).__name__}
    now = datetime.now(UTC)
    for n in to_send:
        n.emailed_at, n.email_status = now, "SENT"
    return {"sent": len(to_send), "status": "SENT"}


# ---------------------------------------------------------------- daily summary
async def build_daily_summary(db: AsyncSession, user_id: uuid.UUID, now: datetime | None = None) -> Notification | None:
    now = now or datetime.now(UTC)
    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    if settings_row is None or not (settings_row.notification_settings or {}).get("daily_summary_enabled", True):
        return None
    threshold = int((settings_row.notification_settings or {}).get("high_match_threshold", 80))
    day = local_today(settings_row.timezone, now)
    since = now - timedelta(hours=24)

    async def count(stmt: Any) -> int:
        return int(await db.scalar(stmt) or 0)

    discovered = await count(select(func.count()).select_from(JobMatch).where(
        JobMatch.user_id == user_id, JobMatch.discovered_at >= since))
    high = await count(select(func.count()).select_from(JobMatch).where(
        JobMatch.user_id == user_id, JobMatch.discovered_at >= since, JobMatch.match_score >= threshold))
    submitted = await count(select(func.count()).select_from(Application).where(
        Application.user_id == user_id, Application.submitted_at >= since,
        Application.confirmation_type.is_not(None)))
    actions = await count(select(func.count()).select_from(Application).where(
        Application.user_id == user_id, Application.status.in_(ACTION_STATUSES)))
    interviews = (await db.scalars(select(Application).where(
        Application.user_id == user_id, Application.status == ApplicationStatus.INTERVIEW_SCHEDULED,
        Application.interview_at >= now, Application.interview_at <= now + timedelta(days=7))
        .order_by(Application.interview_at))).all()

    lines = [f"New jobs found: {discovered} ({high} scoring {threshold}%+)",
             f"Applications submitted: {submitted}",
             f"Waiting for you: {actions} (approvals, answers, CAPTCHA/assisted, reviews)"]
    if interviews:
        lines.append("Upcoming interviews: " + "; ".join(
            f"{a.company_name} - {a.job_title} on {a.interview_at:%a %d %b %H:%M} UTC" for a in interviews))
    return await notify(db, user_id, NotificationType.DAILY_SUMMARY, f"Your daily summary for {day:%d %b %Y}",
                        "\n".join(lines), dedup_key=f"daily:{day.isoformat()}",
                        data={"discovered": discovered, "high_matches": high, "submitted": submitted,
                              "actions": actions, "interviews": len(interviews)})


# ---------------------------------------------------------------- event helpers
async def notify_high_matches(db: AsyncSession, user_id: uuid.UUID, since: datetime, limit: int = 20) -> int:
    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    threshold = int(((settings_row.notification_settings or {}) if settings_row else {}).get("high_match_threshold", 80))
    rows = (await db.execute(select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(
        JobMatch.user_id == user_id, JobMatch.discovered_at >= since, JobMatch.match_score >= threshold)
        .order_by(JobMatch.match_score.desc()).limit(limit))).all()
    created = 0
    for match, job in rows:
        note = await notify(db, user_id, NotificationType.HIGH_MATCH,
                            f"{match.match_score}% match: {job.title} at {job.company_name}",
                            f"{job.location or 'Location not stated'} - {job.original_url}",
                            data={"job_id": str(job.id), "score": match.match_score}, dedup_key=f"high:{job.id}")
        created += int(note is not None)
    return created


STATUS_NOTIFICATIONS: dict[ApplicationStatus, tuple[NotificationType, str]] = {
    ApplicationStatus.APPLIED: (NotificationType.APPLICATION_SUBMITTED, "Applied: {title} at {company}"),
    ApplicationStatus.APPLICATION_FAILED: (NotificationType.APPLICATION_FAILED, "Application failed: {title} at {company}"),
    ApplicationStatus.NEEDS_INPUT: (NotificationType.ACTION_REQUIRED, "Answer needed: {title} at {company}"),
    ApplicationStatus.PENDING_APPROVAL: (NotificationType.ACTION_REQUIRED, "Approve? {title} at {company}"),
    ApplicationStatus.ASSISTED: (NotificationType.ACTION_REQUIRED, "Finish it yourself: {title} at {company}"),
    ApplicationStatus.NEEDS_REVIEW: (NotificationType.ACTION_REQUIRED, "Please check: {title} at {company}"),
    ApplicationStatus.INTERVIEW_SCHEDULED: (NotificationType.INTERVIEW, "Interview: {title} at {company}"),
}


async def applied_message(db: AsyncSession, app: Application, how: str) -> str:
    """'You applied on 06 Dec 2026 for the role X at Y.' (the date in your timezone)."""
    from zoneinfo import ZoneInfo

    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == app.user_id))
    when = (app.submitted_at or datetime.now(UTC))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    try:
        when = when.astimezone(ZoneInfo(settings_row.timezone if settings_row else "UTC"))
    except Exception:  # noqa: BLE001
        pass
    text = f"You applied on {when:%d %b %Y} for the role {app.job_title} at {app.company_name}."
    return f"{text} {how}".strip()


async def notify_application_status(db: AsyncSession, app: Application, status: ApplicationStatus,
                                    message: str) -> None:
    spec = STATUS_NOTIFICATIONS.get(status)
    if spec is None:
        return
    type_, title = spec
    if status == ApplicationStatus.APPLIED:
        message = await applied_message(db, app, message)
    await notify(db, app.user_id, type_, title.format(title=app.job_title, company=app.company_name), message,
                 data={"application_id": str(app.id), "status": status.value},
                 dedup_key=f"app:{app.id}:{status.value}:{app.attempts}")
