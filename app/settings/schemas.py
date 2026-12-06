from datetime import datetime
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.database.models.enums import ApprovalMode, EmploymentType, RemotePreference, ResumeMode
from app.profiles.schemas import _clean_str_list
from app.settings.defaults import MATCH_WEIGHT_KEYS

NULLABLE_SETTINGS = {"per_company_daily_limit"}


def _validate_weights(weights: dict[str, int] | None) -> dict[str, int] | None:
    if weights is None:
        return None
    if set(weights) != set(MATCH_WEIGHT_KEYS):
        raise ValueError(f"match_weights must contain exactly: {', '.join(MATCH_WEIGHT_KEYS)}")
    if any(v < 0 for v in weights.values()):
        raise ValueError("match_weights values cannot be negative")
    if sum(weights.values()) != 100:
        raise ValueError("match_weights must add up to 100")
    return weights


class HybridRules(BaseModel):
    """HYBRID mode: an eligible job is auto-submitted only if it passes every rule; otherwise it waits for you."""

    model_config = ConfigDict(extra="forbid")

    min_confidence: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    approval_channels: list[Literal["ATS_FORM", "EMAIL"]] = Field(
        default_factory=list, description="Always ask before applying through these channels")
    approval_companies: list[str] = Field(default_factory=list, description="Always ask for these companies")
    approval_if_missing_required_skills: bool = True
    approval_if_remote_abroad: bool = True

    @field_validator("approval_companies")
    @classmethod
    def _companies(cls, v: list[str]) -> list[str]:
        return _clean_str_list(v) or []

    @field_validator("approval_channels")
    @classmethod
    def _channels(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))


NotificationTypeName = Literal["DAILY_SUMMARY", "HIGH_MATCH", "APPLICATION_SUBMITTED", "APPLICATION_FAILED",
                              "ACTION_REQUIRED", "INTERVIEW", "STATUS_UPDATE"]


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_enabled: bool = True
    email_types: list[NotificationTypeName] = Field(default_factory=lambda: [
        "DAILY_SUMMARY", "HIGH_MATCH", "APPLICATION_SUBMITTED", "APPLICATION_FAILED", "ACTION_REQUIRED", "INTERVIEW",
        "STATUS_UPDATE"], description="Which notifications are also emailed (all always appear in-app)")
    high_match_threshold: int = Field(default=80, ge=0, le=100)
    daily_summary_enabled: bool = True
    inbox_tracking_enabled: bool = True
    job_alerts_enabled: bool = Field(default=True, description="Send jobs that can't be auto-applied to you, with a "
                                                               "link and a cover letter")
    job_alert_channels: list[Literal["EMAIL", "WHATSAPP"]] = Field(default_factory=lambda: ["EMAIL"])
    job_alert_min_score: int = Field(default=60, ge=0, le=100)
    job_alert_max_jobs: int = Field(default=10, ge=1, le=30)
    whatsapp_types: list[NotificationTypeName] = Field(
        default_factory=lambda: ["APPLICATION_SUBMITTED", "INTERVIEW"],
        description='Also sent to WhatsApp (if connected), e.g. "You applied on 06 Dec 2026 for the role ..."')

    @field_validator("job_alert_channels")
    @classmethod
    def _channels(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @field_validator("email_types", "whatsapp_types")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))


def _valid_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f'Unknown timezone "{value}" (use an IANA name such as Asia/Kolkata)') from None
    return value


class UserJobSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_filtering_enabled: bool
    minimum_match_score: int
    daily_limit_enabled: bool
    daily_application_limit: int
    approval_mode: ApprovalMode
    hybrid_auto_apply_min_score: int
    duplicate_prevention: bool
    duplicate_window_days: int
    resume_mode: ResumeMode
    automation_paused: bool
    search_interval_minutes: int
    match_weights: dict[str, int]
    auto_apply_enabled: bool
    require_approval_low_confidence: bool
    per_company_daily_limit: int | None
    timezone: str
    hybrid_rules: HybridRules
    dry_run_mode: bool
    cover_letter_enabled: bool
    smart_answers_enabled: bool
    notification_settings: NotificationSettings
    updated_at: datetime


class UserJobSettingsUpdate(BaseModel):
    job_filtering_enabled: bool | None = None
    minimum_match_score: int | None = Field(default=None, ge=0, le=100)
    daily_limit_enabled: bool | None = None
    daily_application_limit: int | None = Field(default=None, ge=1, le=1000)
    approval_mode: ApprovalMode | None = None
    hybrid_auto_apply_min_score: int | None = Field(default=None, ge=0, le=100)
    duplicate_prevention: bool | None = None
    duplicate_window_days: int | None = Field(default=None, ge=1, le=365)
    resume_mode: ResumeMode | None = None
    automation_paused: bool | None = None
    search_interval_minutes: int | None = Field(default=None, ge=15, le=10_080)
    match_weights: dict[str, int] | None = None
    auto_apply_enabled: bool | None = Field(default=None, description="false = never submit without your approval")
    require_approval_low_confidence: bool | None = None
    per_company_daily_limit: int | None = Field(default=None, ge=1, le=50,
                                                description="Max applications per company per day (null = no cap)")
    timezone: str | None = Field(default=None, max_length=64)
    hybrid_rules: HybridRules | None = None
    dry_run_mode: bool | None = Field(
        default=None, description="true = fill forms and screenshot them, but never click submit")
    cover_letter_enabled: bool | None = Field(default=None, description="Write a cover letter for every job")
    smart_answers_enabled: bool | None = Field(
        default=None, description="Answer skill and 'why this role?' questions from your verified profile")
    notification_settings: NotificationSettings | None = None

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return None if v is None else _valid_timezone(v)

    @field_validator("match_weights")
    @classmethod
    def _weights(cls, v: dict[str, int] | None) -> dict[str, int] | None:
        return _validate_weights(v)

    @model_validator(mode="after")
    def _no_nulls(self) -> Self:
        # Every setting has a value; "null" in a PATCH body is a mistake, not "unset".
        nulls = [k for k in self.model_fields_set if getattr(self, k) is None and k not in NULLABLE_SETTINGS]
        if nulls:
            raise ValueError(f"These settings cannot be null: {', '.join(sorted(nulls))}")
        return self


class JobPreferenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    desired_titles: list[str]
    preferred_locations: list[str]
    markets: list[str]
    remote_countries: list[str]
    remote_preference: RemotePreference
    employment_types: list[EmploymentType]
    min_salary: int | None
    salary_currency: str
    keywords: list[str]
    excluded_keywords: list[str]
    excluded_companies: list[str]
    updated_at: datetime


class JobPreferenceUpdate(BaseModel):
    desired_titles: list[str] | None = None
    preferred_locations: list[str] | None = None
    markets: list[str] | None = Field(default=None, description='ISO country codes and/or "REMOTE"')
    remote_countries: list[str] | None = Field(
        default=None, description="Accept remote roles restricted to these countries (ISO codes, e.g. US, GB, DE, FR)")
    remote_preference: RemotePreference | None = None
    employment_types: list[EmploymentType] | None = None
    min_salary: int | None = Field(default=None, ge=0)
    salary_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    keywords: list[str] | None = None
    excluded_keywords: list[str] | None = None
    excluded_companies: list[str] | None = None

    @field_validator("desired_titles", "preferred_locations", "keywords", "excluded_keywords",
                     "excluded_companies")
    @classmethod
    def _clean(cls, v: list[str] | None) -> list[str] | None:
        return _clean_str_list(v)

    @field_validator("markets")
    @classmethod
    def _markets(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [m.strip().upper() for m in v if m.strip()]
        for m in cleaned:
            if m != "REMOTE" and not (len(m) == 2 and m.isalpha()):
                raise ValueError(f'Invalid market "{m}": use a 2-letter country code (e.g. IN) or REMOTE')
        if not cleaned:
            raise ValueError("At least one market is required")
        return list(dict.fromkeys(cleaned))

    @field_validator("remote_countries")
    @classmethod
    def _remote_countries(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [c.strip().upper() for c in v if c.strip()]
        for c in cleaned:
            if not (len(c) == 2 and c.isalpha()):
                raise ValueError(f'Invalid country "{c}": use a 2-letter ISO code (US, GB, DE, FR, ...)')
        return list(dict.fromkeys(cleaned))

    @field_validator("employment_types")
    @classmethod
    def _types(cls, v: list[EmploymentType] | None) -> list[EmploymentType] | None:
        if v is not None and not v:
            raise ValueError("At least one employment type is required")
        return list(dict.fromkeys(v)) if v else v
