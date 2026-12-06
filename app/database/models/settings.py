"""Per-user job preferences and automation settings (all user-editable)."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin
from app.database.models.enums import ApprovalMode, RemotePreference, ResumeMode, str_enum
from app.settings.defaults import (
    DEFAULT_JOB_PREFERENCES as P,
)
from app.settings.defaults import (
    DEFAULT_USER_JOB_SETTINGS as S,
)
from app.settings.defaults import (
    default_hybrid_rules,
    default_match_weights,
    default_notification_settings,
)


class JobPreference(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "job_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )
    desired_titles: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    preferred_locations: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    # ISO country codes plus "REMOTE", e.g. ["IN", "REMOTE"].
    markets: Mapped[list[str]] = mapped_column(JSONType, default=lambda: list(P["markets"]), nullable=False)
    # Remote-only roles restricted to these countries are accepted, e.g. ["US", "GB", "DE", "FR"].
    remote_countries: Mapped[list[str]] = mapped_column(
        JSONType, default=lambda: list(P["remote_countries"]), server_default=text('\'["US", "GB", "DE", "FR"]\''),
        nullable=False,
    )
    remote_preference: Mapped[RemotePreference] = mapped_column(
        str_enum(RemotePreference, "remote_preference"), default=P["remote_preference"], nullable=False
    )
    employment_types: Mapped[list[str]] = mapped_column(
        JSONType, default=lambda: list(P["employment_types"]), nullable=False
    )
    min_salary: Mapped[int | None] = mapped_column(BigInteger)
    salary_currency: Mapped[str] = mapped_column(String(3), default=P["salary_currency"], nullable=False)
    keywords: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    excluded_keywords: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)
    excluded_companies: Mapped[list[str]] = mapped_column(JSONType, default=list, nullable=False)


class UserJobSettings(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "user_job_settings"
    __table_args__ = (
        CheckConstraint("minimum_match_score BETWEEN 0 AND 100", name="min_score_range"),
        CheckConstraint("hybrid_auto_apply_min_score BETWEEN 0 AND 100", name="hybrid_score_range"),
        CheckConstraint("daily_application_limit >= 1", name="daily_limit_positive"),
        CheckConstraint("duplicate_window_days >= 1", name="dup_window_positive"),
        CheckConstraint("search_interval_minutes >= 15", name="search_interval_min"),
        CheckConstraint("per_company_daily_limit IS NULL OR per_company_daily_limit >= 1",
                        name="per_company_limit_positive"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )

    # Filtering: the toggle and the threshold are independent settings.
    job_filtering_enabled: Mapped[bool] = mapped_column(
        Boolean, default=S["job_filtering_enabled"], nullable=False
    )
    minimum_match_score: Mapped[int] = mapped_column(Integer, default=S["minimum_match_score"], nullable=False)

    # Daily limit: can be switched off without losing the configured number.
    daily_limit_enabled: Mapped[bool] = mapped_column(Boolean, default=S["daily_limit_enabled"], nullable=False)
    daily_application_limit: Mapped[int] = mapped_column(
        Integer, default=S["daily_application_limit"], nullable=False
    )

    approval_mode: Mapped[ApprovalMode] = mapped_column(
        str_enum(ApprovalMode, "approval_mode"), default=S["approval_mode"], nullable=False
    )
    # HYBRID: jobs scoring at least this are auto-submitted, the rest wait for approval.
    hybrid_auto_apply_min_score: Mapped[int] = mapped_column(
        Integer, default=S["hybrid_auto_apply_min_score"], nullable=False
    )

    duplicate_prevention: Mapped[bool] = mapped_column(Boolean, default=S["duplicate_prevention"], nullable=False)
    duplicate_window_days: Mapped[int] = mapped_column(Integer, default=S["duplicate_window_days"], nullable=False)

    resume_mode: Mapped[ResumeMode] = mapped_column(
        str_enum(ResumeMode, "resume_mode"), default=S["resume_mode"], nullable=False
    )

    automation_paused: Mapped[bool] = mapped_column(Boolean, default=S["automation_paused"], nullable=False)
    search_interval_minutes: Mapped[int] = mapped_column(
        Integer, default=S["search_interval_minutes"], nullable=False
    )
    match_weights: Mapped[dict[str, Any]] = mapped_column(JSONType, default=default_match_weights, nullable=False)

    auto_apply_enabled: Mapped[bool] = mapped_column(Boolean, default=S["auto_apply_enabled"], server_default=true(),
                                                     nullable=False)
    require_approval_low_confidence: Mapped[bool] = mapped_column(
        Boolean, default=S["require_approval_low_confidence"], server_default=true(), nullable=False
    )
    per_company_daily_limit: Mapped[int | None] = mapped_column(
        Integer, default=S["per_company_daily_limit"], server_default="3"
    )
    timezone: Mapped[str] = mapped_column(String(64), default=S["timezone"], server_default=S["timezone"],
                                          nullable=False)
    dry_run_mode: Mapped[bool] = mapped_column(Boolean, default=S["dry_run_mode"], server_default=true(),
                                               nullable=False)
    # A cover letter for every job: added to email applications and to forms that ask for one, and included in job
    # alerts for jobs you apply to yourself.
    cover_letter_enabled: Mapped[bool] = mapped_column(Boolean, default=S["cover_letter_enabled"],
                                                       server_default=true(), nullable=False)
    # Answer extra screening questions from your verified profile (skills yes/no, motivation questions with AI).
    smart_answers_enabled: Mapped[bool] = mapped_column(Boolean, default=S["smart_answers_enabled"],
                                                        server_default=true(), nullable=False)
    notification_settings: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=default_notification_settings,
        server_default=text('\'{"email_enabled": true, "email_types": ["DAILY_SUMMARY", "HIGH_MATCH", '
                            '"APPLICATION_SUBMITTED", "APPLICATION_FAILED", "ACTION_REQUIRED", "INTERVIEW", '
                            '"STATUS_UPDATE"], "high_match_threshold": 80, "daily_summary_enabled": true, '
                            '"inbox_tracking_enabled": true}\''),
        nullable=False,
    )
    hybrid_rules: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=default_hybrid_rules,
        server_default=text('\'{"min_confidence": "MEDIUM", "approval_channels": [], "approval_companies": [], '
                            '"approval_if_missing_required_skills": true, "approval_if_remote_abroad": true}\''),
        nullable=False,
    )


class DailyApplicationCounter(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Applications submitted per user per local day (the user's timezone defines the day)."""

    __tablename__ = "daily_application_counters"
    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_daily_application_counters_user_day"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True,
                                               nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    automatic: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    approved: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    per_company: Mapped[dict[str, int]] = mapped_column(JSONType, default=dict, nullable=False)
