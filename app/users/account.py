"""Your data: download everything (ZIP), or delete your account and all of it.

Required by India's DPDP Act and the EU GDPR (right of access / right to erasure).
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import Base
from app.database.models import (
    Application,
    ApplicationLog,
    CandidateProfile,
    GeneratedResume,
    Resume,
    User,
)
from app.resumes.storage import StorageBackend

# Never exported: secrets, and the password hash.
SECRET_COLUMNS = {("users", "hashed_password"), ("email_integrations", "password"),
                  ("whatsapp_integrations", "api_key")}
SKIP_TABLES = {"jobs", "job_sources", "job_skills"}   # shared job data, not yours (your matches are exported)


def _row(obj: Any) -> dict[str, Any]:
    table = obj.__table__.name
    return {c.key: getattr(obj, c.key) for c in inspect(obj).mapper.column_attrs
            if (table, c.key) not in SECRET_COLUMNS}


async def export_data(db: AsyncSession, user: User, storage: StorageBackend) -> bytes:
    data: dict[str, Any] = {"exported_at": datetime.now(UTC), "user": _row(user)}
    profile = await db.scalar(select(CandidateProfile).where(CandidateProfile.user_id == user.id))
    for mapper in sorted(Base.registry.mappers, key=lambda m: m.class_.__name__):
        cls = mapper.class_
        table = cls.__table__.name
        if table in SKIP_TABLES or table == "users":
            continue
        if "user_id" in cls.__table__.c:
            rows = (await db.scalars(select(cls).where(cls.user_id == user.id))).all()
        elif "profile_id" in cls.__table__.c and profile is not None:
            rows = (await db.scalars(select(cls).where(cls.profile_id == profile.id))).all()
        elif cls is ApplicationLog:
            rows = (await db.scalars(select(ApplicationLog).join(Application).where(
                Application.user_id == user.id))).all()
        else:
            continue
        data[table] = [_row(r) for r in rows]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("lojob-data.json", json.dumps(data, default=str, indent=2, ensure_ascii=False))
        z.writestr("README.txt", "Your LOJOB data.\nlojob-data.json: everything stored about you (one section per "
                                 "table).\nfiles/: your uploaded resumes and the tailored resumes made for you.\n"
                                 "Passwords and connection keys are never included.\n")
        for r in (await db.scalars(select(Resume).where(Resume.user_id == user.id))).all():
            try:
                z.writestr(f"files/resumes/{r.id}-{r.original_filename}", await storage.load(r.storage_key))
            except Exception:  # noqa: BLE001 - a missing file shouldn't stop the export
                continue
        for g in (await db.scalars(select(GeneratedResume).where(GeneratedResume.user_id == user.id))).all():
            try:
                z.writestr(f"files/tailored/{g.id}-{g.filename}", await storage.load(g.storage_key))
            except Exception:  # noqa: BLE001
                continue
    return buf.getvalue()


async def delete_account(db: AsyncSession, user_id: uuid.UUID, storage: StorageBackend) -> int:
    """Delete stored files, then the user row (every table cascades from it). Returns files removed."""
    keys: list[str] = []
    keys += (await db.scalars(select(Resume.storage_key).where(Resume.user_id == user_id))).all()
    keys += (await db.scalars(select(GeneratedResume.storage_key).where(GeneratedResume.user_id == user_id))).all()
    keys += [k for k in (await db.scalars(select(Application.evidence_key).where(
        Application.user_id == user_id))).all() if k]
    removed = 0
    for key in keys:
        try:
            await storage.delete(key)
            removed += 1
        except Exception:  # noqa: BLE001 - already gone
            continue
    user = await db.get(User, user_id)
    if user is not None:
        await db.delete(user)
    return removed
