"""Create, store and reuse tailored resumes (Phase 6)."""

import asyncio
import hashlib
import re
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.jd_analyzer import JobRequirements, rule_based_requirements
from app.apply_engine.form_engine import run_in_own_loop
from app.database.models import CandidateProfile, Job
from app.database.models.generated_resume import GeneratedResume
from app.resumes.storage import StorageBackend
from app.resumes.tailor import TailoredResume, profile_fingerprint, render_html, render_pdf, tailor

PdfRenderer = Callable[[str], Awaitable[bytes]]


class NotEnoughToTailorError(Exception):
    pass


async def _default_renderer(page_html: str) -> bytes:
    return await asyncio.to_thread(run_in_own_loop, lambda: render_pdf(page_html))


_renderer_override: PdfRenderer | None = None   # tests


def set_renderer_override(renderer: PdfRenderer | None) -> None:
    global _renderer_override
    _renderer_override = renderer


async def render_pdf_bytes(page_html: str) -> bytes:
    """Render any HTML page to PDF (the test override applies here too)."""
    return await (_renderer_override or _default_renderer)(page_html)


def _requirements(job: Job) -> JobRequirements:
    if job.requirements:
        return JobRequirements.model_validate(job.requirements)
    return rule_based_requirements(job.title, job.description, min_years=job.experience_min,
                                   max_years=job.experience_max)


def _filename(name: str, company: str) -> str:
    clean = lambda s: re.sub(r"[^\w .-]+", "", s).strip()[:60]  # noqa: E731
    return f"{clean(name) or 'Resume'} - {clean(company) or 'Application'}.pdf"


async def generate_for_job(db: AsyncSession, storage: StorageBackend, user_id: uuid.UUID, job: Job, *,
                           application_id: uuid.UUID | None = None, force: bool = False) -> GeneratedResume:
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user_id))
    if profile is None:
        raise NotEnoughToTailorError("No profile")
    if not any(s.is_verified for s in profile.skills) and not any(e.is_verified for e in profile.experience):
        raise NotEnoughToTailorError("Add and verify skills or experience to build a tailored resume")
    key = hashlib.sha256(f"{profile_fingerprint(profile)}|{job.content_hash}".encode()).hexdigest()
    existing = await db.scalar(select(GeneratedResume).where(
        GeneratedResume.user_id == user_id, GeneratedResume.job_id == job.id)
        .order_by(GeneratedResume.version.desc()).limit(1))
    if existing is not None and existing.profile_hash == key and not force:
        if application_id and existing.application_id is None:
            existing.application_id = application_id
        return existing

    req = _requirements(job)
    resume: TailoredResume = tailor(profile, job_title=job.title, job_description=job.description,
                                    required=req.required_skills, preferred=req.preferred_skills)
    pdf = await (_renderer_override or _default_renderer)(render_html(resume))
    version = int(await db.scalar(select(func.max(GeneratedResume.version)).where(
        GeneratedResume.user_id == user_id, GeneratedResume.job_id == job.id)) or 0) + 1
    gen_id = uuid.uuid4()
    storage_key = f"{user_id}/generated/{gen_id}.pdf"
    await storage.save(storage_key, pdf)
    row = GeneratedResume(id=gen_id, user_id=user_id, job_id=job.id, application_id=application_id, version=version,
                          filename=_filename(profile.full_name, job.company_name), storage_key=storage_key,
                          sha256=hashlib.sha256(pdf).hexdigest(), file_size=len(pdf), profile_hash=key,
                          content=resume.as_dict(), changes=resume.changes)
    db.add(row)
    await db.flush()
    return row
