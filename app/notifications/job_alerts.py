"""Job alerts: matching jobs that can't be applied to automatically are sent to you (email and/or WhatsApp).

Which jobs: scored at least `job_alert_min_score`, found in the last 14 days, not alerted before, and either
  * from a site that doesn't allow automated applications (LinkedIn, Naukri, Indeed, Foundit, Workday, ...), or
  * an automatic attempt stopped (CAPTCHA, sign-in wall, a question only you can answer, or it failed).
Jobs that auto-apply will handle, or that wait for your approval, are not included (you get other notifications).
Each job comes with its link and, if cover letters are on, a cover letter ready to paste.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.provider import LLMProvider
from app.automation.decision import Outcome
from app.automation.service import decision_for, load_context
from app.core.config import get_settings
from app.database.models import (
    Job,
    JobMatch,
    Notification,
    NotificationType,
    User,
    UserJobSettings,
    WhatsAppIntegration,
)
from app.database.models.applications import Application, ApplicationStatus
from app.database.models.enums import JobStatus, MatchStatus
from app.jobs.cover_letters import ensure_cover_letter
from app.notifications.service import Mailer, notify, resolve_mailer
from app.notifications.whatsapp import WhatsAppError, send_whatsapp

log = logging.getLogger(__name__)
LOOKBACK = timedelta(days=14)
STOPPED = {
    ApplicationStatus.ASSISTED: "Automatic apply stopped (CAPTCHA, sign-in or no form): apply yourself",
    ApplicationStatus.NEEDS_INPUT: "The form asks a question only you can answer",
    ApplicationStatus.APPLICATION_FAILED: "The automatic attempt failed",
}
DEFAULTS = {"job_alerts_enabled": True, "job_alert_channels": ["EMAIL"], "job_alert_min_score": 60,
            "job_alert_max_jobs": 10}

_mailer_override: Mailer | None = None   # tests


def set_alert_mailer_override(mailer: Mailer | None) -> None:
    global _mailer_override
    _mailer_override = mailer


@dataclass
class AlertItem:
    job: Job
    match: JobMatch
    reason: str
    cover_letter: str | None = None


def _prefs(settings_row: UserJobSettings) -> dict[str, Any]:
    prefs = dict(DEFAULTS)
    prefs.update({k: v for k, v in (settings_row.notification_settings or {}).items() if k in DEFAULTS})
    return prefs


async def pick_jobs(db: AsyncSession, user_id: uuid.UUID, min_score: int, limit: int) -> list[AlertItem]:
    ctx = await load_context(db, user_id)
    since = datetime.now(UTC) - LOOKBACK
    rows = (await db.execute(
        select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.user_id == user_id, JobMatch.alerted_at.is_(None), JobMatch.match_score >= min_score,
            JobMatch.discovered_at >= since, Job.status == JobStatus.ACTIVE,
            JobMatch.status.in_((MatchStatus.MATCHED, MatchStatus.READY_TO_APPLY, MatchStatus.APPLICATION_FAILED)))
        .order_by(JobMatch.match_score.desc()).limit(limit * 5))).all()
    if not rows:
        return []
    apps = {a.job_id: a for a in (await db.scalars(select(Application).where(
        Application.user_id == user_id, Application.job_id.in_([j.id for _, j in rows])))).all()}
    items: list[AlertItem] = []
    for match, job in rows:
        app = apps.get(job.id)
        if app is not None:
            if app.status in STOPPED:
                items.append(AlertItem(job, match, STOPPED[app.status]))
        elif decision_for(ctx, job, match).outcome == Outcome.USER_ASSISTED:
            items.append(AlertItem(job, match, f"{_site(job)} doesn't allow automated applications"))
        if len(items) >= limit:
            break
    return items


def _site(job: Job) -> str:
    names = {"linkedin": "LinkedIn", "naukri": "Naukri", "indeed": "Indeed", "foundit": "Foundit",
             "workday": "Workday"}
    return names.get(job.ats_type or "", names.get(job.source_key.split("_")[0], "This site"))


def _job_link(job: Job) -> str:
    return job.apply_url or job.original_url


def email_body(items: list[AlertItem], base_url: str) -> str:
    out = [f"{len(items)} matching job{'s' if len(items) != 1 else ''} to apply to yourself. "
           "Each has its link" + (" and a cover letter you can paste." if any(i.cover_letter for i in items) else ".")]
    for n, i in enumerate(items, 1):
        loc = f" ({i.job.location})" if i.job.location else ""
        out += ["", "=" * 60, f"{n}. {i.job.title} at {i.job.company_name}{loc}",
                f"   Match: {i.match.match_score}%   |   {i.reason}", f"   Apply: {_job_link(i.job)}",
                f"   In LOJOB: {base_url}/jobs/{i.job.id}"]
        if i.cover_letter:
            out += ["", "   Cover letter:", "   " + "-" * 40]
            out += ["   " + line if line else "" for line in i.cover_letter.splitlines()]
            out += ["   " + "-" * 40]
    out += ["", "--", "You get these because job alerts are on in your LOJOB settings (Notifications)."]
    return "\n".join(out)


def whatsapp_text(items: list[AlertItem], base_url: str) -> str:
    lines = [f"*LOJOB*: {len(items)} job{'s' if len(items) != 1 else ''} to apply to yourself"]
    for n, i in enumerate(items, 1):
        lines.append(f"\n{n}. *{i.job.title}* - {i.job.company_name} ({i.match.match_score}%)\n{_job_link(i.job)}")
    if any(i.cover_letter for i in items):
        lines.append(f"\nCover letters: {base_url}/jobs (open a job) or in your email")
    text = "\n".join(lines)
    while len(text) > 1400 and len(lines) > 2:   # stay within one WhatsApp message
        lines.pop(-2 if lines[-1].startswith("\nCover") else -1)
        text = "\n".join(lines) + "\n...more in LOJOB"
    return text


async def send_job_alerts(db: AsyncSession, user_id: uuid.UUID, *, llm: LLMProvider | None = None,
                          force: bool = False) -> dict[str, Any]:
    """Build and send one alert for new not-auto-applicable jobs. Commit is left to the caller."""
    settings_row = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    if settings_row is None:
        return {"status": "NO_SETTINGS", "jobs": 0}
    prefs = _prefs(settings_row)
    if not prefs["job_alerts_enabled"] and not force:
        return {"status": "DISABLED", "jobs": 0}
    items = await pick_jobs(db, user_id, int(prefs["job_alert_min_score"]), int(prefs["job_alert_max_jobs"]))
    if not items:
        return {"status": "NOTHING_NEW", "jobs": 0}

    if settings_row.cover_letter_enabled:
        for i in items:
            try:
                letter = await ensure_cover_letter(db, user_id, i.job, i.match, llm)
                i.cover_letter = letter.text if letter else None
            except Exception:  # noqa: BLE001 - never block the alert
                log.exception("Cover letter for %s failed", i.job.id)
    now = datetime.now(UTC)
    for i in items:
        i.match.alerted_at = now

    base = get_settings().APP_BASE_URL.rstrip("/")
    channels = set(prefs["job_alert_channels"])
    result: dict[str, Any] = {"status": "SENT", "jobs": len(items), "email": "OFF", "whatsapp": "OFF"}

    note = await notify(db, user_id, NotificationType.JOB_ALERT,
                        f"{len(items)} job{'s' if len(items) != 1 else ''} to apply to yourself",
                        "\n".join(f"{i.match.match_score}% {i.job.title} at {i.job.company_name}: {i.reason}"
                                  for i in items),
                        data={"job_ids": [str(i.job.id) for i in items]})

    if "EMAIL" in channels:
        user = await db.get(User, user_id)
        mailer = _mailer_override or await resolve_mailer(db, user_id)
        if mailer is None or user is None:
            result["email"] = "NOT_CONFIGURED"
        else:
            subject = (f"LOJOB: apply to {items[0].job.title} at {items[0].job.company_name}" if len(items) == 1
                       else f"LOJOB: {len(items)} matching jobs to apply to yourself")
            try:
                await asyncio.to_thread(mailer, user.email, subject, email_body(items, base))
                result["email"] = "SENT"
            except Exception as exc:  # noqa: BLE001
                result["email"] = f"FAILED: {type(exc).__name__}"
    if "WHATSAPP" in channels:
        wa = await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user_id))
        if wa is None or not wa.enabled:
            result["whatsapp"] = "NOT_CONFIGURED"
        else:
            try:
                await send_whatsapp(wa.phone, wa.api_key, whatsapp_text(items, base))
                wa.last_sent_at, wa.last_error = now, None
                result["whatsapp"] = "SENT"
            except WhatsAppError as exc:
                wa.last_error = str(exc)[:500]
                result["whatsapp"] = f"FAILED: {exc}"[:200]
    if note is not None:
        # The alert was delivered here directly: keep the batched notification email from repeating it.
        note.emailed_at = now if result["email"] == "SENT" else None
        note.email_status = "SENT" if result["email"] == "SENT" else "SKIPPED"
        note.data = {**note.data, "delivery": {k: result[k] for k in ("email", "whatsapp")}}
    return result


async def latest_alert(db: AsyncSession, user_id: uuid.UUID) -> Notification | None:
    return await db.scalar(select(Notification).where(Notification.user_id == user_id,
                                                      Notification.type == NotificationType.JOB_ALERT)
                           .order_by(Notification.created_at.desc()).limit(1))
