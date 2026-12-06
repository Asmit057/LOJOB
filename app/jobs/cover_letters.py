"""Cover letter per job match: written once, reused until your verified profile or the job changes."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine.cover_letter import CoverLetter, material_hash, verified_material, write_cover_letter
from app.ai_engine.provider import LLMProvider
from app.database.models import CandidateProfile, Job, JobMatch


async def ensure_cover_letter(db: AsyncSession, user_id: uuid.UUID, job: Job, match: JobMatch,
                              llm: LLMProvider | None, *, force: bool = False) -> CoverLetter | None:
    """Return the cover letter for this match, writing (and storing) it if needed. None without a profile."""
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user_id))
    if profile is None or not profile.full_name:
        return None
    key = material_hash(verified_material(profile), job.content_hash or "")
    if not force and match.cover_letter and match.cover_letter_hash == key:
        return CoverLetter(match.cover_letter, match.cover_letter_method or "template")
    letter = await write_cover_letter(profile, job_title=job.title, company=job.company_name,
                                      job_description=job.description or "",
                                      matched_skills=list(match.matched_skills or []), llm=llm)
    match.cover_letter, match.cover_letter_method, match.cover_letter_hash = letter.text, letter.method, key
    return letter
