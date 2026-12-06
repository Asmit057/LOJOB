"""Builds decision inputs from the database, previews the auto-apply queue, and checks readiness."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.automation.decision import Decision, DecisionInput, Outcome, decide
from app.automation.limits import Usage, get_usage
from app.core.config import get_settings
from app.database.models import (
    AnswerBankEntry,
    CandidateProfile,
    EmailIntegration,
    Job,
    JobMatch,
    JobPreference,
    Resume,
    UserJobSettings,
    UserSourceConfig,
)
from app.database.models.enums import AnswerCategory, ApprovalMode, JobStatus, MatchStatus

DUPLICATE_TITLE_SIMILARITY = 92
# Statuses that mean "already applied, or an application is in progress" for duplicate prevention.
IN_FLIGHT = (MatchStatus.APPLIED, MatchStatus.PENDING_APPROVAL, MatchStatus.READY_TO_APPLY)


@dataclass
class UserContext:
    settings: UserJobSettings
    usage: Usage
    profile_verified: bool
    has_primary_resume: bool
    source_auto_apply: dict[str, bool]
    previous: list[tuple[Job, JobMatch]] = field(default_factory=list)   # in-flight/applied, within the window


async def load_context(db: AsyncSession, user_id: uuid.UUID) -> UserContext:
    s = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    assert s is not None
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user_id))
    primary = await db.scalar(select(Resume.id).where(Resume.user_id == user_id, Resume.is_primary.is_(True)))
    configs = (await db.scalars(select(UserSourceConfig).where(UserSourceConfig.user_id == user_id))).all()
    since = datetime.now(UTC) - timedelta(days=s.duplicate_window_days)
    previous = [(j, m) for m, j in (await db.execute(
        select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.user_id == user_id, JobMatch.status.in_(IN_FLIGHT), JobMatch.updated_at >= since)
    )).all()]
    return UserContext(
        settings=s, usage=await get_usage(db, s), profile_verified=bool(profile and profile.is_verified),
        has_primary_resume=primary is not None,
        source_auto_apply={c.source_key: c.auto_apply_enabled for c in configs}, previous=previous,
    )


def _same_role(a: Job, b: Job) -> bool:
    return a.id == b.id or (a.normalized_company == b.normalized_company and
                            fuzz.token_sort_ratio(a.normalized_title, b.normalized_title) >= DUPLICATE_TITLE_SIMILARITY)


def find_duplicate(ctx: UserContext, job: Job, match: JobMatch, queued: list[Job] | None = None) -> str | None:
    if not ctx.settings.duplicate_prevention:
        return None
    for other_job, other_match in ctx.previous:
        if other_match.id != match.id and _same_role(job, other_job):
            when = other_match.updated_at.date().isoformat() if other_match.updated_at else "recently"
            state = "applied" if other_match.status == MatchStatus.APPLIED else "already queued"
            return f"{state} to {other_job.company_name} - {other_job.title} ({when})"
    for q in queued or []:
        if _same_role(job, q):
            return f"same role as a higher-scored job in this queue ({q.company_name} - {q.title})"
    return None


def decision_for(ctx: UserContext, job: Job, match: JobMatch, queued: list[Job] | None = None, *,
                 user_chose: bool = False) -> Decision:
    """Whether and how this job can be applied to.

    The minimum match score only limits automatic applying: when you pick a job yourself (user_chose), it is not a
    reason to refuse. Every other check (verified profile, resume, duplicates, closed job...) still applies.
    """
    s = ctx.settings
    # A job below your minimum score is labelled DISCOVERED (not a match); if you pick it yourself, treat it as one.
    match_status = MatchStatus.MATCHED if user_chose and match.status == MatchStatus.DISCOVERED else match.status
    return decide(DecisionInput(
        approval_mode=str(s.approval_mode), auto_apply_enabled=s.auto_apply_enabled,
        automation_paused=s.automation_paused, job_filtering_enabled=s.job_filtering_enabled and not user_chose,
        minimum_match_score=s.minimum_match_score, hybrid_min_score=s.hybrid_auto_apply_min_score,
        hybrid_rules=dict(s.hybrid_rules or {}), require_approval_low_confidence=s.require_approval_low_confidence,
        resume_mode=str(s.resume_mode), profile_verified=ctx.profile_verified,
        has_primary_resume=ctx.has_primary_resume,
        source_auto_apply_enabled=ctx.source_auto_apply.get(job.source_key, True),
        job_status=str(job.status), apply_channel=str(job.apply_channel), source_key=job.source_key,
        company=job.company_name, match_status=str(match_status), match_score=match.match_score,
        confidence=match.confidence, missing_skills=list(match.missing_skills or []),
        location_fit=match.location_fit, duplicate_of=find_duplicate(ctx, job, match, queued),
    ))


@dataclass
class Planned:
    job: Job
    match: JobMatch
    decision: Decision
    when: str | None = None          # AUTO_APPLY only: "today" or why it waits


async def plan_queue(db: AsyncSession, user_id: uuid.UUID) -> tuple[UserContext, list[Planned]]:
    """Decide every active job in score order, applying today's daily and per-company budgets.

    Both the preview and the auto-apply runner use this, so what you preview is what runs.
    """
    ctx = await load_context(db, user_id)
    rows = [(j, m) for m, j in (await db.execute(
        select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id)
        .where(JobMatch.user_id == user_id, Job.status == JobStatus.ACTIVE,
               JobMatch.status.notin_((MatchStatus.DISMISSED, MatchStatus.APPLIED)))
        .order_by(JobMatch.match_score.desc().nulls_last(), Job.posted_at.desc().nulls_last(), Job.id)
    )).all()]
    remaining = ctx.usage.remaining
    company_left: dict[str, int | None] = {}
    queued: list[Job] = []
    planned: list[Planned] = []
    for job, match in rows:
        decision = decision_for(ctx, job, match, queued)
        item = Planned(job, match, decision)
        if decision.outcome in (Outcome.AUTO_APPLY, Outcome.NEEDS_APPROVAL):
            queued.append(job)
        if decision.outcome == Outcome.AUTO_APPLY:
            key = job.normalized_company
            if key not in company_left:
                company_left[key] = ctx.usage.company_remaining(job.company_name)
            if remaining <= 0:
                item.when = "later: daily limit reached, waits for the next day"
            elif company_left[key] is not None and company_left[key] <= 0:
                item.when = f"later: per-company limit ({ctx.settings.per_company_daily_limit}/day) reached"
            else:
                remaining -= 1
                if company_left[key] is not None:
                    company_left[key] -= 1
                item.when = "today"
        planned.append(item)
    return ctx, planned


async def preview_queue(db: AsyncSession, user_id: uuid.UUID, *, limit: int = 50) -> dict[str, Any]:
    """Dry run of the auto-apply queue: what would happen to each matched job, best scores first."""
    ctx, planned = await plan_queue(db, user_id)
    counts = {"auto_apply_today": 0, "auto_apply_later": 0, "needs_approval": 0, "user_assisted": 0, "blocked": 0}
    blocked_reasons: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for p in planned:
        outcome = p.decision.outcome
        if outcome == Outcome.AUTO_APPLY:
            counts["auto_apply_today" if p.when == "today" else "auto_apply_later"] += 1
        elif outcome == Outcome.NEEDS_APPROVAL:
            counts["needs_approval"] += 1
        elif outcome == Outcome.USER_ASSISTED:
            counts["user_assisted"] += 1
        else:
            counts["blocked"] += 1
            for reason in p.decision.blockers:
                category = reason.split(":")[0].split("(")[0].strip()
                blocked_reasons[category] = blocked_reasons.get(category, 0) + 1
        if len(items) < limit:
            items.append({
                "job_id": p.job.id, "title": p.job.title, "company_name": p.job.company_name,
                "location": p.job.location, "source_key": p.job.source_key, "apply_channel": p.job.apply_channel,
                "original_url": p.job.original_url, "match_score": p.match.match_score,
                "confidence": p.match.confidence, "outcome": outcome, "when": p.when, "reasons": p.decision.reasons,
            })
    return {
        "approval_mode": ctx.settings.approval_mode, "filtering_enabled": ctx.settings.job_filtering_enabled,
        "minimum_match_score": ctx.settings.minimum_match_score, "automation_paused": ctx.settings.automation_paused,
        "usage": ctx.usage, "summary": counts, "blocked_reasons": blocked_reasons, "items": items,
        "total_considered": len(planned),
    }


# ---------------------------------------------------------------- readiness
async def readiness(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    ctx = await load_context(db, user_id)
    s = ctx.settings
    prefs = await db.scalar(select(JobPreference).where(JobPreference.user_id == user_id))
    answers = (await db.scalars(select(AnswerBankEntry).where(AnswerBankEntry.user_id == user_id,
                                                              AnswerBankEntry.is_verified.is_(True)))).all()
    email = await db.scalar(select(EmailIntegration.id).where(EmailIntegration.user_id == user_id))
    scored = await db.scalar(select(JobMatch.id).where(JobMatch.user_id == user_id,
                                                       JobMatch.match_score.is_not(None)).limit(1))
    have_categories = {a.category for a in answers}

    checks: list[dict[str, str]] = []

    def add(key: str, level: str, ok: bool, message: str) -> None:
        checks.append({"key": key, "level": "ok" if ok else level, "message": message})

    add("profile_verified", "blocker", ctx.profile_verified,
        "Profile verified" if ctx.profile_verified else "Verify your profile: automation only uses verified data")
    add("resume", "blocker", ctx.has_primary_resume,
        "Primary resume uploaded" if ctx.has_primary_resume else "Upload your resume (Setup wizard or Resumes page)")
    add("desired_titles", "warning", bool(prefs and prefs.desired_titles),
        "Desired titles set" if prefs and prefs.desired_titles else
        "Set desired job titles: they drive search feeds and role matching")
    missing = [c.value.replace("_", " ").lower() for c in (AnswerCategory.NOTICE_PERIOD, AnswerCategory.SALARY,
                                                           AnswerCategory.WORK_AUTHORIZATION)
               if c not in have_categories]
    add("answer_bank", "warning", not missing,
        "Common screening answers saved" if not missing else
        "Add verified answers for: " + ", ".join(missing) + " (otherwise applications pause to ask you)")
    risky = s.approval_mode == ApprovalMode.AUTO and s.auto_apply_enabled and not s.job_filtering_enabled
    add("filtering", "warning", not risky,
        "Filtering is on or approval is required" if not risky else
        "AUTO mode with filtering OFF: any scored job can be submitted (best scores first). Consider turning "
        "filtering on with a minimum score of about 70")
    add("daily_limit", "warning", s.daily_limit_enabled,
        f"Daily limit: {s.daily_application_limit}" if s.daily_limit_enabled else
        f"Daily limit is off: the responsible-use ceiling of {ctx.usage.hard_cap}/day still applies")
    add("automation", "info", not s.automation_paused,
        "Automation running" if not s.automation_paused else "Automation is paused")
    add("dry_run", "info", not s.dry_run_mode,
        "Live mode: applications are really submitted" if not s.dry_run_mode else
        "Dry-run mode ON: forms are filled and screenshotted but nothing is submitted. Review a few dry runs, "
        "then set dry_run_mode=false to go live")
    sending = await db.scalar(select(EmailIntegration.send_enabled).where(EmailIntegration.user_id == user_id))
    add("email_sending", "info", bool(sending),
        "Email applications can be sent" if sending else
        "Email sending is off: 'email your CV' jobs are prepared for you to send yourself")
    add("email_alerts", "info", email is not None,
        "Email connected for LinkedIn/Naukri/Indeed/Foundit alerts" if email else
        "Connect your inbox (read-only) to discover jobs from LinkedIn/Naukri/Indeed/Foundit alerts")
    ai_cfg = get_settings().ai()
    add("ai", "info", ai_cfg is not None,
        f"AI enabled ({ai_cfg.provider}): smarter matching, cover letters and screening answers" if ai_cfg else
        "No AI key: matching, cover letters and answers use built-in rules (set AI_PROVIDER=gemini for free AI)")
    add("jobs_scored", "info", scored is not None,
        "Jobs discovered and scored" if scored else "Run discovery (POST /jobs/discover)")

    blockers = [c for c in checks if c["level"] == "blocker"]
    return {"ready_for_auto_apply": not blockers, "approval_mode": s.approval_mode, "checks": checks}
