"""Job alerts (email / WhatsApp), the WhatsApp connection, and cover letters per job."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.ai_engine.provider import get_llm_provider
from app.core.audit import record_audit
from app.core.dependencies import CurrentUser, DBSession
from app.database.models import Job, JobMatch, WhatsAppIntegration
from app.jobs.cover_letters import ensure_cover_letter
from app.notifications.job_alerts import send_job_alerts
from app.notifications.whatsapp import WhatsAppError, normalize_phone, send_whatsapp

router = APIRouter(tags=["Job alerts & cover letters"])


# ---------------------------------------------------------------- WhatsApp
class WhatsAppIn(BaseModel):
    phone: str = Field(description="Your WhatsApp number with country code, e.g. +919876543210")
    api_key: str | None = Field(default=None, min_length=3, max_length=100,
                                description="Your CallMeBot key (leave empty to keep the saved one)")
    enabled: bool = True

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_phone(v)


class WhatsAppOut(BaseModel):
    connected: bool
    phone_masked: str | None = None
    enabled: bool = False
    last_sent_at: datetime | None = None
    last_error: str | None = None


def _out(row: WhatsAppIntegration | None) -> WhatsAppOut:
    if row is None:
        return WhatsAppOut(connected=False)
    return WhatsAppOut(connected=True, phone_masked=row.phone[:3] + "*" * max(0, len(row.phone) - 6) + row.phone[-3:],
                       enabled=row.enabled, last_sent_at=row.last_sent_at, last_error=row.last_error)


@router.get("/integrations/whatsapp", response_model=WhatsAppOut)
async def get_whatsapp(user: CurrentUser, db: DBSession) -> WhatsAppOut:
    return _out(await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user.id)))


@router.put("/integrations/whatsapp", response_model=WhatsAppOut)
async def put_whatsapp(payload: WhatsAppIn, user: CurrentUser, db: DBSession, request: Request) -> WhatsAppOut:
    row = await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user.id))
    if row is None:
        if not payload.api_key:
            raise HTTPException(422, "Enter the API key CallMeBot sent you")
        row = WhatsAppIntegration(user_id=user.id, phone=payload.phone, api_key=payload.api_key.strip(),
                                  enabled=payload.enabled)
        db.add(row)
    else:
        row.phone, row.enabled = payload.phone, payload.enabled
        if payload.api_key:
            row.api_key = payload.api_key.strip()
        row.last_error = None
    record_audit(db, action="integrations.whatsapp_save", user_id=user.id, request=request)
    await db.commit()
    return _out(row)


@router.post("/integrations/whatsapp/test", summary="Send a test message to your WhatsApp")
async def test_whatsapp(user: CurrentUser, db: DBSession) -> dict[str, Any]:
    row = await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user.id))
    if row is None:
        raise HTTPException(404, "Connect WhatsApp first")
    try:
        await send_whatsapp(row.phone, row.api_key, "LOJOB test: WhatsApp job alerts are working.")
    except WhatsAppError as exc:
        row.last_error = str(exc)[:500]
        await db.commit()
        return {"ok": False, "message": str(exc)}
    row.last_error = None
    await db.commit()
    return {"ok": True, "message": "Test message sent. It can take a few seconds to arrive."}


@router.delete("/integrations/whatsapp", status_code=status.HTTP_204_NO_CONTENT)
async def delete_whatsapp(user: CurrentUser, db: DBSession, request: Request) -> None:
    row = await db.scalar(select(WhatsAppIntegration).where(WhatsAppIntegration.user_id == user.id))
    if row is not None:
        await db.delete(row)
        record_audit(db, action="integrations.whatsapp_delete", user_id=user.id, request=request)
        await db.commit()


# ---------------------------------------------------------------- alerts
@router.post("/notifications/job-alerts/send", summary="Send a job alert now (jobs you have to apply to yourself)")
async def send_alert_now(user: CurrentUser, db: DBSession) -> dict[str, Any]:
    result = await send_job_alerts(db, user.id, llm=get_llm_provider(), force=True)
    await db.commit()
    return result


# ---------------------------------------------------------------- cover letters
class CoverLetterOut(BaseModel):
    job_id: uuid.UUID
    cover_letter: str
    method: str
    notes: list[str] = []


async def _job_and_match(db: DBSession, user_id: uuid.UUID, job_id: uuid.UUID) -> tuple[Job, JobMatch]:
    row = (await db.execute(select(Job, JobMatch).join(JobMatch, JobMatch.job_id == Job.id).where(
        JobMatch.user_id == user_id, Job.id == job_id))).first()
    if row is None:
        raise HTTPException(404, "Job not found")
    return row[0], row[1]


@router.get("/jobs/{job_id}/cover-letter", response_model=CoverLetterOut,
            summary="This job's cover letter (written now if there isn't one yet)")
async def get_cover_letter(job_id: uuid.UUID, user: CurrentUser, db: DBSession) -> CoverLetterOut:
    job, match = await _job_and_match(db, user.id, job_id)
    letter = await ensure_cover_letter(db, user.id, job, match, get_llm_provider())
    if letter is None:
        raise HTTPException(409, "Add your name and verify your profile first")
    await db.commit()
    return CoverLetterOut(job_id=job.id, cover_letter=letter.text, method=letter.method, notes=letter.notes)


@router.post("/jobs/{job_id}/cover-letter", response_model=CoverLetterOut, summary="Write a fresh cover letter")
async def regenerate_cover_letter(job_id: uuid.UUID, user: CurrentUser, db: DBSession) -> CoverLetterOut:
    job, match = await _job_and_match(db, user.id, job_id)
    letter = await ensure_cover_letter(db, user.id, job, match, get_llm_provider(), force=True)
    if letter is None:
        raise HTTPException(409, "Add your name and verify your profile first")
    await db.commit()
    return CoverLetterOut(job_id=job.id, cover_letter=letter.text, method=letter.method, notes=letter.notes)
