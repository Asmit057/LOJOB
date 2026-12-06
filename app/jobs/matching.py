"""Scores a user's discovered jobs and keeps auto-apply eligibility in sync with their settings.

* Job-level work (requirement analysis, embeddings) is cached on the job by content hash and shared by users.
* A match is re-scored only when the profile, preferences, job content or scoring version changed.
* Filtering never hides scores: with filtering OFF every scored job is MATCHED (eligible); with filtering ON only
  jobs at or above the user's minimum score are MATCHED, the rest stay DISCOVERED.
"""

import asyncio
import hashlib
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.embeddings import EmbeddingProvider, LexicalSimilarity, embedding_similarity
from app.ai_engine.jd_analyzer import JobRequirements, llm_requirements, rule_based_requirements
from app.ai_engine.job_matcher import (
    SCORING_VERSION,
    Candidate,
    JobInput,
    candidate_education_level,
    component_scores,
    explain,
    role_cap_for,
    score_job,
    weighted_total,
)
from app.ai_engine.provider import LLMError, LLMProvider
from app.ai_engine.skill_extractor import canonical_skill
from app.core.config import Settings, get_settings
from app.database.models import CandidateProfile, Job, JobMatch, JobPreference, UserJobSettings
from app.database.models.enums import JobStatus, MatchStatus
from app.job_sources.utils import extract_experience

log = logging.getLogger(__name__)
SCORABLE = (MatchStatus.DISCOVERED, MatchStatus.MATCHED, MatchStatus.PENDING_APPROVAL, MatchStatus.READY_TO_APPLY)
LLM_MIN_PRESCORE = 30
LLM_CONCURRENCY = 4


# ---------------------------------------------------------------- candidate (verified data only)
async def build_candidate(db: AsyncSession, user_id: uuid.UUID) -> tuple[Candidate, CandidateProfile] | None:
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user_id))
    prefs = await db.scalar(select(JobPreference).where(JobPreference.user_id == user_id))
    if profile is None or prefs is None:
        return None
    pending = set(profile.unverified_fields or [])

    def field(name: str) -> Any:
        return None if name in pending else getattr(profile, name)

    skills: dict[str, str] = {}
    for s in profile.skills:
        if s.is_verified:
            name = canonical_skill(s.name)
            skills[name.lower()] = name
    for item in [*profile.experience, *profile.projects]:
        if item.is_verified:
            for tech in item.technologies or []:
                name = canonical_skill(tech)
                skills.setdefault(name.lower(), name)

    designation = field("current_designation")
    titles = list(dict.fromkeys([*prefs.desired_titles, *([designation] if designation else [])]))
    floor, currency = prefs.min_salary, prefs.salary_currency
    if floor is None and field("expected_salary_min") is not None:
        floor, currency = profile.expected_salary_min, profile.salary_currency

    verified_exp = [e for e in profile.experience if e.is_verified]
    verified_proj = [p for p in profile.projects if p.is_verified]
    text_parts = [*titles, field("summary") or "", ", ".join(skills.values())]
    text_parts += [f"{e.title} at {e.company}. {e.description or ''} {' '.join(e.achievements or [])}"
                   for e in verified_exp]
    text_parts += [f"{p.name}. {p.description or ''}" for p in verified_proj]

    candidate = Candidate(
        skills=skills,
        years=field("total_experience_years"),
        education=candidate_education_level([f"{e.degree} {e.field_of_study or ''}" for e in profile.education
                                             if e.is_verified]),
        titles=titles,
        markets=list(prefs.markets),
        remote_countries=list(prefs.remote_countries),
        preferred_locations=list(prefs.preferred_locations),
        remote_preference=str(prefs.remote_preference),
        employment_types=list(prefs.employment_types),
        salary_floor=floor,
        salary_currency=currency,
        profile_text="\n".join(p for p in text_parts if p).strip(),
        profile_verified=profile.is_verified,
    )
    return candidate, profile


# ---------------------------------------------------------------- job-level caches
# Bump when the rule-based analysis improves: cached requirements are then rebuilt on the next scoring.
RULES_VERSION = "r2"


def requirements_key(job: Job) -> str:
    return _hash(job.content_hash, RULES_VERSION)


def ensure_rule_requirements(job: Job) -> JobRequirements:
    if job.requirements is not None and job.requirements_hash == requirements_key(job):
        return JobRequirements.model_validate(job.requirements)
    lo, hi = job.experience_min, job.experience_max
    if lo is None and hi is None:  # e.g. "Software Architect (10+ years)" states it only in the title
        lo, hi = extract_experience(job.title.replace("_", " "))
    req = rule_based_requirements(job.title, job.description, min_years=lo, max_years=hi)
    job.requirements, job.requirements_method = req.model_dump(), req.method
    job.requirements_hash = requirements_key(job)
    return req


def _job_text(job: Job) -> str:
    return f"{job.title}\n{job.company_name}\n{job.location or ''}\n{job.description}"


def _hash(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


async def _ensure_embeddings(embedder: EmbeddingProvider, profile: CandidateProfile, candidate: Candidate,
                             jobs: list[Job], cap: int) -> tuple[list[float] | None, int]:
    created = 0
    phash = _hash(embedder.model, candidate.profile_text)
    if profile.embedding is None or profile.embedding_hash != phash:
        profile.embedding = (await embedder.embed([candidate.profile_text or " "]))[0]
        profile.embedding_model, profile.embedding_hash = embedder.model, phash
        created += 1
    todo = [j for j in jobs if j.embedding is None or j.embedding_hash != _hash(embedder.model, j.content_hash)][:cap]
    if todo:
        vectors = await embedder.embed([_job_text(j) for j in todo])
        for job, vector in zip(todo, vectors, strict=True):
            job.embedding, job.embedding_model = vector, embedder.model
            job.embedding_hash = _hash(embedder.model, job.content_hash)
        created += len(todo)
    return profile.embedding, created


# ---------------------------------------------------------------- scoring
def _apply(match: JobMatch, job: Job, candidate: Candidate, req: JobRequirements, sim: float | None, method: str,
           weights: dict[str, int], fingerprint: str) -> int | None:
    result = score_job(candidate, JobInput(
        title=job.title, description=job.description, location=job.location, is_remote=job.is_remote,
        workplace_type=str(job.workplace_type), employment_type=str(job.employment_type) if job.employment_type
        else None, salary_min=job.salary_min, salary_max=job.salary_max, salary_currency=job.salary_currency,
        salary_period=job.salary_period, requirements=req, description_similarity=sim, similarity_method=method,
    ))
    breakdown = result.breakdown()
    breakdown["requirements"] = {"method": req.method, "responsibilities": req.responsibilities,
                                 "education_level": req.education_level, "notes": req.notes}
    score, confidence, contributions = weighted_total(component_scores(breakdown), weights, role_cap_for(breakdown))
    breakdown["contributions"] = contributions
    match.match_score, match.confidence, match.breakdown = score, confidence, breakdown
    match.matched_skills, match.missing_skills = result.matched_skills, result.missing_skills
    match.experience_fit, match.location_fit, match.education_fit = (result.experience_fit, result.location_fit,
                                                                     result.education_fit)
    match.explanation = explain(score, confidence, breakdown, contributions)
    match.scored_at = datetime.now(UTC)
    match.scoring_hash = _hash(fingerprint, job.content_hash, job.requirements_hash, req.method, method,
                               SCORING_VERSION)
    return score


async def score_user_matches(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    llm: LLMProvider | None = None,
    embedder: EmbeddingProvider | None = None,
    settings: Settings | None = None,
    job_ids: list[uuid.UUID] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    settings = settings or get_settings()
    built = await build_candidate(db, user_id)
    user_settings = await db.scalar(select(UserJobSettings).where(UserJobSettings.user_id == user_id))
    stats: dict[str, Any] = {"scored": 0, "unchanged": 0, "llm_analyzed": 0, "embeddings_created": 0,
                             "similarity_method": None, "notes": []}
    if built is None or user_settings is None:
        return stats
    candidate, profile = built

    stmt = (select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id)
            .where(JobMatch.user_id == user_id, JobMatch.status.in_(SCORABLE), Job.status == JobStatus.ACTIVE))
    all_rows = [(m, j) for m, j in (await db.execute(stmt)).all()]
    # The TF-IDF corpus is always the user's whole job set, so one job scores the same alone or in a batch.
    rows = [(m, j) for m, j in all_rows if j.id in set(job_ids)] if job_ids else all_rows
    if not rows:
        return stats

    weights = dict(user_settings.match_weights)
    method = "tf-idf"
    profile_vec: list[float] | None = None
    if embedder is not None:
        try:
            profile_vec, created = await _ensure_embeddings(embedder, profile, candidate, [j for _, j in rows],
                                                            settings.AI_EMBEDDINGS_MAX_PER_RUN)
            stats["embeddings_created"] = created
            method = "embeddings"
        except LLMError as exc:
            stats["notes"].append(f"Embeddings unavailable ({exc}); used TF-IDF similarity")
    lexical = LexicalSimilarity([_job_text(j) for _, j in all_rows] + [candidate.profile_text]) \
        if method == "tf-idf" else None
    fingerprint = _hash(candidate.fingerprint(), method)

    def similarity(job: Job) -> tuple[float | None, str]:
        if not candidate.profile_text:
            return None, "none"
        same_model = embedder is not None and job.embedding_model == embedder.model
        if profile_vec is not None and job.embedding is not None and same_model:
            sim_range = getattr(embedder, "similarity_range", (0.15, 0.60))
            return embedding_similarity(profile_vec, job.embedding, sim_range), "embeddings"
        if lexical is None:  # embedding cap reached for this job: fall back for now
            return LexicalSimilarity([_job_text(job), candidate.profile_text]).similarity(
                candidate.profile_text, _job_text(job)), "tf-idf"
        return lexical.similarity(candidate.profile_text, _job_text(job)), "tf-idf"

    stats["similarity_method"] = method
    scored: list[tuple[JobMatch, Job, int | None]] = []
    for match, job in rows:
        req = ensure_rule_requirements(job)
        sim, sim_method = similarity(job)
        expected = _hash(fingerprint, job.content_hash, job.requirements_hash, req.method, sim_method,
                         SCORING_VERSION)
        if not force and match.scoring_hash == expected and match.match_score is not None:
            stats["unchanged"] += 1
            continue
        scored.append((match, job, _apply(match, job, candidate, req, sim, sim_method, weights, fingerprint)))

    # LLM refinement for the most promising jobs (bounded per run; cached on the job for all users).
    if llm is not None and settings.AI_JD_ANALYSIS_MAX_PER_RUN > 0:
        todo = [(m, j, s) for m, j, s in scored
                if j.requirements_method != "rules+llm" and (s or 0) >= LLM_MIN_PRESCORE]
        todo.sort(key=lambda t: t[2] or 0, reverse=True)
        todo = todo[: settings.AI_JD_ANALYSIS_MAX_PER_RUN]
        semaphore = asyncio.Semaphore(LLM_CONCURRENCY)

        async def analyse(job: Job) -> JobRequirements:
            async with semaphore:
                rules = JobRequirements.model_validate(job.requirements)
                return await llm_requirements(llm, job.title, job.description, rules)

        results = await asyncio.gather(*(analyse(j) for _, j, _ in todo))
        for (match, job, _), req in zip(todo, results, strict=True):
            if req.method == "rules+llm":
                job.requirements, job.requirements_method = req.model_dump(), req.method
                stats["llm_analyzed"] += 1
            sim, sim_method = similarity(job)
            _apply(match, job, candidate, req, sim, sim_method, weights, fingerprint)

    stats["scored"] = len(scored)
    await refresh_eligibility(db, user_id, user_settings)
    return stats


# ---------------------------------------------------------------- settings-driven updates (no re-analysis)
async def refresh_eligibility(db: AsyncSession, user_id: uuid.UUID, user_settings: UserJobSettings) -> int:
    """Apply the filtering toggle and minimum score to scored matches. Returns how many changed."""
    changed = 0
    rows = (await db.scalars(select(JobMatch).where(
        JobMatch.user_id == user_id, JobMatch.status.in_((MatchStatus.DISCOVERED, MatchStatus.MATCHED)),
        JobMatch.match_score.is_not(None)))).all()
    for match in rows:
        eligible = (not user_settings.job_filtering_enabled) or match.match_score >= user_settings.minimum_match_score
        new = MatchStatus.MATCHED if eligible else MatchStatus.DISCOVERED
        if match.status != new:
            match.status = new
            changed += 1
    return changed


async def recompute_totals(db: AsyncSession, user_id: uuid.UUID, weights: dict[str, int]) -> int:
    """Re-weight stored component scores after the user changes match weights."""
    rows = (await db.scalars(select(JobMatch).where(JobMatch.user_id == user_id,
                                                    JobMatch.breakdown.is_not(None)))).all()
    for match in rows:
        breakdown = dict(match.breakdown or {})
        score, confidence, contributions = weighted_total(component_scores(breakdown), weights,
                                                          role_cap_for(breakdown))
        breakdown["contributions"] = contributions
        match.breakdown, match.match_score, match.confidence = breakdown, score, confidence
        match.explanation = explain(score, confidence, breakdown, contributions)
    return len(rows)
