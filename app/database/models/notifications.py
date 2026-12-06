"""In-app notifications (also delivered by email, grouped into one message per batch)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.database.models.enums import str_enum


class NotificationType(StrEnum):
    DAILY_SUMMARY = "DAILY_SUMMARY"
    HIGH_MATCH = "HIGH_MATCH"
    APPLICATION_SUBMITTED = "APPLICATION_SUBMITTED"
    APPLICATION_FAILED = "APPLICATION_FAILED"
    ACTION_REQUIRED = "ACTION_REQUIRED"      # needs your approval / answers / to finish (CAPTCHA, login)
    INTERVIEW = "INTERVIEW"
    STATUS_UPDATE = "STATUS_UPDATE"          # e.g. a suggested status from a company reply
    JOB_ALERT = "JOB_ALERT"                  # jobs to apply to yourself (sent by email / WhatsApp with cover letters)


class Notification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup"),
        Index("ix_notifications_user_read", "user_id", "read_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    type: Mapped[NotificationType] = mapped_column(str_enum(NotificationType, "notification_type"), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    dedup_key: Mapped[str | None] = mapped_column(String(200))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_status: Mapped[str | None] = mapped_column(String(30))  # SENT / SKIPPED / NOT_CONFIGURED / FAILED / DISABLED
