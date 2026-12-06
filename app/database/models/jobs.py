"""Job sources, tracked companies, collected jobs, per-user discoveries and discovery runs."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import false as sa_false
from sqlalchemy import true as sa_true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import EncryptedString
from app.database.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin, utcnow
from app.database.models.enums import (
    ApplyChannel,
    EmploymentType,
    JobStatus,
    MatchStatus,
    RunStatus,
    SourceKind,
    SourceStatus,
    WorkplaceType,
    str_enum,
)


class JobSource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One row per connector (system-wide health). Synced from the connector registry."""

    __tablename__ = "job_sources"

    key: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[SourceKind] = mapped_column(str_enum(SourceKind, "source_kind"), nullable=False)
    auto_apply_supported: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[SourceStatus] = mapped_column(
        str_enum(SourceStatus, "source_status"), default=SourceStatus.UNKNOWN, nullable=False
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(1000))


class UserSourceConfig(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A user's on/off switch and last-run info for each source."""

    __tablename__ = "user_source_configs"
    __table_args__ = (UniqueConstraint("user_id", "source_key", name="uq_user_source_configs_user_source"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Discover from this source but never submit automatically to it (applications then need approval).
    auto_apply_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true(), nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(30))
    last_error: Mapped[str | None] = mapped_column(String(1000))
    last_job_count: Mapped[int | None] = mapped_column(Integer)


class TrackedCompany(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A company whose public job board (or careers page) the user wants scanned."""

    __tablename__ = "tracked_companies"
    __table_args__ = (
        UniqueConstraint("user_id", "ats_type", "board_token", name="uq_tracked_companies_user_board"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    ats_type: Mapped[str] = mapped_column(String(30), nullable=False)
    board_token: Mapped[str | None] = mapped_column(String(255))
    careers_url: Mapped[str | None] = mapped_column(String(1000))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_seeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="UNCHECKED", nullable=False)  # OK/NOT_FOUND/ERROR
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_job_count: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(String(500))


class EmailIntegration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Read-only IMAP access to the user's inbox, used only to read job-alert emails."""

    __tablename__ = "email_integrations"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )
    imap_host: Mapped[str] = mapped_column(String(255), nullable=False)
    imap_port: Mapped[int] = mapped_column(Integer, default=993, nullable=False)
    username: Mapped[str] = mapped_column(String(320), nullable=False)
    password: Mapped[str] = mapped_column(EncryptedString(), nullable=False)  # app password, encrypted
    folder: Mapped[str] = mapped_column(String(255), default="INBOX", nullable=False)
    lookback_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Sending (email applications). Off until you enable it; uses the same app password.
    smtp_host: Mapped[str | None] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer, default=465, server_default="465", nullable=False)
    smtp_security: Mapped[str] = mapped_column(String(10), default="SSL", server_default="SSL", nullable=False)
    send_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false(), nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))


class WhatsAppIntegration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Job alerts to your own WhatsApp number through CallMeBot (free, personal use: you activate your own key)."""

    __tablename__ = "whatsapp_integrations"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False
    )
    phone: Mapped[str] = mapped_column(EncryptedString(), nullable=False)       # with country code, e.g. +9198...
    api_key: Mapped[str] = mapped_column(EncryptedString(), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))


class Job(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A job posting from one source. Duplicates across sources point at one canonical row."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("source_key", "external_id", name="uq_jobs_source_external"),
        Index("ix_jobs_company_canonical", "normalized_company", "canonical_job_id"),
    )

    source_key: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    normalized_title: Mapped[str] = mapped_column(String(300), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_company: Mapped[str] = mapped_column(String(255), nullable=False)
    department: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)  # plain text, untrusted
    location: Mapped[str | None] = mapped_column(String(500))
    is_remote: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    workplace_type: Mapped[WorkplaceType] = mapped_column(
        str_enum(WorkplaceType, "workplace_type"), default=WorkplaceType.UNKNOWN, nullable=False
    )
    employment_type: Mapped[EmploymentType | None] = mapped_column(str_enum(EmploymentType, "employment_type"))
    experience_min: Mapped[float | None] = mapped_column(Float)
    experience_max: Mapped[float | None] = mapped_column(Float)
    salary_min: Mapped[int | None] = mapped_column(BigInteger)
    salary_max: Mapped[int | None] = mapped_column(BigInteger)
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_period: Mapped[str | None] = mapped_column(String(10))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    application_deadline: Mapped[date | None] = mapped_column(Date)
    original_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    apply_url: Mapped[str | None] = mapped_column(String(2000))
    apply_channel: Mapped[ApplyChannel] = mapped_column(
        str_enum(ApplyChannel, "apply_channel"), default=ApplyChannel.ASSIST, nullable=False
    )
    apply_email: Mapped[str | None] = mapped_column(String(320))
    ats_type: Mapped[str | None] = mapped_column(String(30))
    ats_board: Mapped[str | None] = mapped_column(String(255))
    auto_apply_supported: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        str_enum(JobStatus, "job_status"), default=JobStatus.ACTIVE, nullable=False
    )
    dedup_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    # Requirement analysis of the description (rules, optionally refined by the LLM), cached per content hash.
    requirements: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    requirements_method: Mapped[str | None] = mapped_column(String(20))
    requirements_hash: Mapped[str | None] = mapped_column(String(64))
    # Semantic embedding of the job text (stored as JSON; the pgvector extension is ready for ANN search later).
    embedding: Mapped[list[float] | None] = mapped_column(JSONType)
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    embedding_hash: Mapped[str | None] = mapped_column(String(64))


class JobSkill(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "job_skills"
    __table_args__ = (UniqueConstraint("job_id", "normalized_name", name="uq_job_skills_job_name"),)

    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(100), index=True, nullable=False)


class JobMatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A (canonical) job discovered for a user. Match scores are added in Phase 4."""

    __tablename__ = "job_matches"
    __table_args__ = (
        UniqueConstraint("user_id", "job_id", name="uq_job_matches_user_job"),
        Index("ix_job_matches_user_status", "user_id", "status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    status: Mapped[MatchStatus] = mapped_column(
        str_enum(MatchStatus, "match_status"), default=MatchStatus.DISCOVERED, nullable=False
    )
    source_key: Mapped[str] = mapped_column(String(50), nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    # Match analysis (Phase 4). match_score is always shown; filtering only gates the auto-apply queue.
    match_score: Mapped[int | None] = mapped_column(Integer, index=True)
    confidence: Mapped[str | None] = mapped_column(String(10))  # HIGH / MEDIUM / LOW
    breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    matched_skills: Mapped[list[str]] = mapped_column(JSONType, default=list, server_default=text("'[]'"),
                                                    nullable=False)
    missing_skills: Mapped[list[str]] = mapped_column(JSONType, default=list, server_default=text("'[]'"),
                                                    nullable=False)
    experience_fit: Mapped[str | None] = mapped_column(String(20))
    location_fit: Mapped[str | None] = mapped_column(String(20))
    education_fit: Mapped[str | None] = mapped_column(String(20))
    explanation: Mapped[str | None] = mapped_column(Text)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scoring_hash: Mapped[str | None] = mapped_column(String(64))  # profile+job+version the score was made from

    # Cover letter for this job (from verified facts only), reused until the profile or the job changes.
    cover_letter: Mapped[str | None] = mapped_column(Text)
    cover_letter_method: Mapped[str | None] = mapped_column(String(40))   # ai:<provider> / template
    cover_letter_hash: Mapped[str | None] = mapped_column(String(64))
    # When this job was sent to you in a job alert (email / WhatsApp) because it can't be applied to automatically.
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DiscoveryRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "discovery_runs"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "run_status"), default=RunStatus.RUNNING,
                                              nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sources: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    jobs_fetched: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    jobs_new: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    jobs_linked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matches_scored: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    matching_error: Mapped[str | None] = mapped_column(String(1000))
    error: Mapped[str | None] = mapped_column(String(1000))
