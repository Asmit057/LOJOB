"""Discovery runner: fetch from every enabled source in parallel, then store, de-duplicate and link jobs.

Isolation guarantees:
* each connector runs in its own task with its own timeout; an exception is recorded, never propagated;
* each source's results are stored inside its own SAVEPOINT, so a bad payload can't roll back other sources.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_engine.embeddings import EmbeddingProvider
from app.ai_engine.provider import LLMProvider
from app.core.config import Settings, get_settings
from app.database.models import (
    CandidateProfile,
    DiscoveryRun,
    EmailIntegration,
    JobMatch,
    JobPreference,
    JobSource,
    TrackedCompany,
    UserSourceConfig,
)
from app.database.models.enums import RunStatus, SourceStatus
from app.job_sources.base import (
    CompanyTarget,
    ConnectorResult,
    EmailAccess,
    HttpFetcher,
    JobSourceConnector,
    NotConfiguredError,
    RateLimitedError,
    SearchCriteria,
)
from app.job_sources.location import location_matches
from app.job_sources.registry import CONNECTOR_CLASSES, build_connector
from app.jobs.dedup import assign_canonical, close_missing, normalize_company, upsert_job
from app.jobs.matching import score_user_matches
from app.notifications.service import dispatch_email, notify_high_matches

log = logging.getLogger(__name__)
FAILING_AFTER = 3
STALE_RUN_MINUTES = 30


@dataclass
class SourceOutcome:
    key: str
    status: str  # OK / PARTIAL / FAILED / RATE_LIMITED / NOT_CONFIGURED / DISABLED / SKIPPED_TOO_SOON
    result: ConnectorResult | None = None
    error: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- sources table
async def ensure_sources(db: AsyncSession) -> dict[str, JobSource]:
    rows = {s.key: s for s in (await db.scalars(select(JobSource))).all()}
    for key, cls in CONNECTOR_CLASSES.items():
        if key not in rows:
            rows[key] = JobSource(key=key, name=cls.display_name, kind=cls.kind,
                                  auto_apply_supported=cls.auto_apply_supported)
            db.add(rows[key])
        else:
            rows[key].name, rows[key].kind = cls.display_name, cls.kind
            rows[key].auto_apply_supported = cls.auto_apply_supported
    await db.flush()
    return rows


async def user_source_configs(db: AsyncSession, user_id: uuid.UUID) -> dict[str, UserSourceConfig]:
    rows = {c.source_key: c for c in (await db.scalars(
        select(UserSourceConfig).where(UserSourceConfig.user_id == user_id))).all()}
    for key in CONNECTOR_CLASSES:
        if key not in rows:
            rows[key] = UserSourceConfig(user_id=user_id, source_key=key, enabled=True)
            db.add(rows[key])
    await db.flush()
    return rows


# ---------------------------------------------------------------- criteria
async def build_criteria(db: AsyncSession, user_id: uuid.UUID, settings: Settings) -> SearchCriteria:
    prefs = await db.scalar(select(JobPreference).where(JobPreference.user_id == user_id))
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user_id))
    companies = (await db.scalars(select(TrackedCompany).where(
        TrackedCompany.user_id == user_id, TrackedCompany.enabled.is_(True)))).all()
    integration = await db.scalar(select(EmailIntegration).where(
        EmailIntegration.user_id == user_id, EmailIntegration.enabled.is_(True)))

    titles = list(prefs.desired_titles) if prefs else []
    if not titles and profile and profile.current_designation:
        titles = [profile.current_designation]
    return SearchCriteria(
        user_id=user_id,
        markets=list(prefs.markets) if prefs else ["IN", "REMOTE"],
        remote_countries=list(prefs.remote_countries) if prefs else [],
        desired_titles=titles,
        keywords=list(prefs.keywords) if prefs else [],
        preferred_locations=list(prefs.preferred_locations) if prefs else [],
        companies=[CompanyTarget(id=c.id, name=c.name, ats_type=c.ats_type, board_token=c.board_token,
                                 careers_url=c.careers_url) for c in companies],
        max_days_old=settings.DISCOVERY_MAX_JOB_AGE_DAYS,
        email=EmailAccess(host=integration.imap_host, port=integration.imap_port, username=integration.username,
                          password=integration.password, folder=integration.folder,
                          lookback_days=integration.lookback_days) if integration else None,
    )


# ---------------------------------------------------------------- run
async def start_run(db: AsyncSession, user_id: uuid.UUID, trigger: str = "manual") -> DiscoveryRun | None:
    """Create a RUNNING run, or return None if one is already running for this user."""
    running = (await db.scalars(select(DiscoveryRun).where(
        DiscoveryRun.user_id == user_id, DiscoveryRun.status == RunStatus.RUNNING))).all()
    now = datetime.now(UTC)
    for run in running:
        started = run.started_at if run.started_at.tzinfo else run.started_at.replace(tzinfo=UTC)
        if now - started > timedelta(minutes=STALE_RUN_MINUTES):
            run.status, run.finished_at, run.error = RunStatus.FAILED, now, "Run timed out"
        else:
            return None
    run = DiscoveryRun(user_id=user_id, trigger=trigger, status=RunStatus.RUNNING, started_at=now)
    db.add(run)
    await db.commit()
    return run


async def _run_connector(connector: JobSourceConnector, criteria: SearchCriteria, limit_s: float) -> SourceOutcome:
    try:
        async with asyncio.timeout(limit_s):
            result = await connector.fetch_jobs(criteria)
    except NotConfiguredError as exc:
        return SourceOutcome(connector.key, "NOT_CONFIGURED", error=str(exc))
    except RateLimitedError as exc:
        return SourceOutcome(connector.key, "RATE_LIMITED", error=str(exc))
    except TimeoutError:
        return SourceOutcome(connector.key, "FAILED", error=f"Timed out after {limit_s:.0f}s")
    except Exception as exc:  # noqa: BLE001 - isolate every connector failure
        log.warning("Connector %s failed: %s", connector.key, exc)
        return SourceOutcome(connector.key, "FAILED", error=str(exc)[:1000] or type(exc).__name__)
    return SourceOutcome(connector.key, "PARTIAL" if result.warnings else "OK", result=result)


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


async def execute_run(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    only_sources: Iterable[str] | None = None,
    settings: Settings | None = None,
    llm: LLMProvider | None = None,
    embedder: EmbeddingProvider | None = None,
) -> None:
    settings = settings or get_settings()
    now = datetime.now(UTC)
    outcomes: list[SourceOutcome] = []

    async with session_factory() as db:
        run = await db.get(DiscoveryRun, run_id)
        if run is None:
            return
        user_id = run.user_id
        await ensure_sources(db)
        configs = await user_source_configs(db, user_id)
        criteria = await build_criteria(db, user_id, settings)
        await db.commit()

    wanted = set(only_sources) if only_sources else set(CONNECTOR_CLASSES)
    headers = {"User-Agent": settings.CONNECTOR_USER_AGENT, "Accept": "application/json, text/html;q=0.9"}
    async with httpx.AsyncClient(timeout=settings.CONNECTOR_TIMEOUT_SECONDS, headers=headers,
                                 follow_redirects=True) as client:
        tasks = []
        for key in CONNECTOR_CLASSES:
            config = configs[key]
            if key not in wanted:
                continue
            if not config.enabled:
                outcomes.append(SourceOutcome(key, "DISABLED"))
                continue
            fetcher = HttpFetcher(client, max_retries=settings.CONNECTOR_MAX_RETRIES,
                                  backoff=settings.CONNECTOR_BACKOFF_SECONDS,
                                  min_interval=settings.CONNECTOR_MIN_REQUEST_INTERVAL_SECONDS)
            connector = build_connector(key, fetcher, settings)
            ok, reason = connector.is_configured(criteria)
            if not ok:
                outcomes.append(SourceOutcome(key, "NOT_CONFIGURED", error=reason))
                continue
            last = _aware(config.last_run_at)
            if last and config.last_status in ("OK", "PARTIAL") and \
                    now - last < timedelta(minutes=connector.min_interval_minutes):
                outcomes.append(SourceOutcome(key, "SKIPPED_TOO_SOON",
                                              error=f"{connector.display_name} is checked at most every "
                                                    f"{connector.min_interval_minutes} min"))
                continue
            tasks.append(_run_connector(connector, criteria, settings.CONNECTOR_RUN_TIMEOUT_SECONDS))
        outcomes.extend(await asyncio.gather(*tasks))

    async with session_factory() as db:
        await _store(db, run_id, criteria, outcomes, now)

    # Score new/changed jobs for this user. Matching problems are recorded on the run, never raised.
    async with session_factory() as db:
        run = await db.get(DiscoveryRun, run_id)
        try:
            stats = await score_user_matches(db, criteria.user_id, llm=llm, embedder=embedder, settings=settings)
            if run is not None:
                run.matches_scored = stats["scored"]
                await notify_high_matches(db, criteria.user_id, since=run.started_at)
            await db.commit()
            await dispatch_email(db, criteria.user_id)
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            log.exception("Scoring after discovery failed")
            await db.rollback()
            run = await db.get(DiscoveryRun, run_id)
            if run is not None:
                run.matching_error = f"{type(exc).__name__}: {exc}"[:1000]
                await db.commit()
            return
    # Jobs you have to apply to yourself (LinkedIn/Naukri/Workday, ...) go out as one alert with cover letters.
    async with session_factory() as db:
        try:
            from app.notifications.job_alerts import send_job_alerts

            await send_job_alerts(db, criteria.user_id, llm=llm)
            await db.commit()
        except Exception:  # noqa: BLE001 - alerts never fail a discovery run
            log.exception("Job alert after discovery failed")
            await db.rollback()


async def _store(db: AsyncSession, run_id: uuid.UUID, criteria: SearchCriteria, outcomes: list[SourceOutcome],
                 now: datetime) -> None:
    run = await db.get(DiscoveryRun, run_id)
    assert run is not None
    sources = await ensure_sources(db)
    configs = await user_source_configs(db, criteria.user_id)
    companies = {c.id: c for c in (await db.scalars(
        select(TrackedCompany).where(TrackedCompany.user_id == criteria.user_id))).all()}
    excluded_companies = set()
    excluded_keywords: list[str] = []
    prefs = await db.scalar(select(JobPreference).where(JobPreference.user_id == criteria.user_id))
    if prefs:
        excluded_companies = {normalize_company(c) for c in prefs.excluded_companies}
        excluded_keywords = [k.lower() for k in prefs.excluded_keywords]

    totals = {"fetched": 0, "new": 0, "linked": 0}
    for outcome in outcomes:
        source, config = sources[outcome.key], configs[outcome.key]
        if outcome.status in ("DISABLED", "NOT_CONFIGURED", "SKIPPED_TOO_SOON"):
            outcome.stats = {"status": outcome.status, "reason": outcome.error}
            continue

        config.last_run_at, config.last_status, config.last_error = now, outcome.status, outcome.error
        source.last_run_at = now
        if outcome.result is None:  # FAILED / RATE_LIMITED
            source.consecutive_failures += 1
            source.status = SourceStatus.FAILING if source.consecutive_failures >= FAILING_AFTER \
                else SourceStatus.DEGRADED
            source.last_error = outcome.error
            outcome.stats = {"status": outcome.status, "error": outcome.error}
            continue

        stats = {"status": outcome.status, "fetched": len(outcome.result.jobs), "in_market": 0, "new": 0,
                 "linked": 0, "closed": 0, "warnings": outcome.result.warnings[:20]}
        try:
            async with db.begin_nested():  # SAVEPOINT: one source's bad data can't undo the others
                await _ingest(db, outcome.result, criteria, excluded_companies, excluded_keywords, stats, now)
                for company_id, (status, count, error) in outcome.result.company_status.items():
                    if company_id in companies:
                        c = companies[company_id]
                        c.status, c.last_job_count, c.last_error, c.last_checked_at = status, count, error, now
        except Exception as exc:  # noqa: BLE001
            log.exception("Storing results from %s failed", outcome.key)
            outcome.status, stats["status"], stats["error"] = "FAILED", "FAILED", f"Storage error: {exc}"[:500]
            config.last_status = "FAILED"

        source.status = SourceStatus.HEALTHY if outcome.status == "OK" else SourceStatus.DEGRADED
        if outcome.status in ("OK", "PARTIAL"):
            source.consecutive_failures, source.last_success_at, source.last_error = 0, now, None
        config.last_job_count = stats["linked"]
        totals["fetched"] += stats["fetched"]
        totals["new"] += stats["new"]
        totals["linked"] += stats["linked"]
        outcome.stats = stats

    ran = [o for o in outcomes if o.status not in ("DISABLED", "NOT_CONFIGURED", "SKIPPED_TOO_SOON")]
    failed = [o for o in ran if o.status in ("FAILED", "RATE_LIMITED")]
    run.status = RunStatus.COMPLETED if not failed else RunStatus.FAILED if len(failed) == len(ran) else \
        RunStatus.PARTIAL
    if not ran:
        run.status = RunStatus.COMPLETED
        run.error = "No source could run; configure sources, companies or preferences"
    run.sources = {o.key: o.stats for o in outcomes}
    run.jobs_fetched, run.jobs_new, run.jobs_linked = totals["fetched"], totals["new"], totals["linked"]
    run.finished_at = datetime.now(UTC)
    await db.commit()


async def _ingest(db: AsyncSession, result: ConnectorResult, criteria: SearchCriteria, excluded_companies: set[str],
                  excluded_keywords: list[str], stats: dict[str, Any], now: datetime) -> None:
    cutoff = now - timedelta(days=criteria.max_days_old * 2)
    for nj in result.jobs:
        if not location_matches(nj.location, nj.is_remote, criteria.markets, criteria.remote_countries):
            continue
        posted = _aware(nj.posted_at)
        if posted and posted < cutoff:
            continue
        stats["in_market"] += 1
        job, created = await upsert_job(db, nj, now)
        stats["new"] += int(created)
        canonical = await assign_canonical(db, job)

        text = f"{nj.title} {nj.description}".lower()
        if canonical.normalized_company in excluded_companies or any(k in text for k in excluded_keywords):
            continue
        match = await db.scalar(select(JobMatch).where(JobMatch.user_id == criteria.user_id,
                                                       JobMatch.job_id == canonical.id))
        if match is None:
            db.add(JobMatch(user_id=criteria.user_id, job_id=canonical.id, source_key=nj.source_key,
                            discovered_at=now, last_seen_at=now))
            await db.flush()
            stats["linked"] += 1
        else:
            match.last_seen_at = now
    for board_key, seen in result.complete_boards.items():
        ats, board = board_key.split(":", 1)
        stats["closed"] += await close_missing(db, ats, board, seen)
