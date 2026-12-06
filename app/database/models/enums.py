from enum import StrEnum

from sqlalchemy import Enum as SAEnum


class ApprovalMode(StrEnum):
    AUTO = "AUTO"
    SEMI_AUTO = "SEMI_AUTO"
    HYBRID = "HYBRID"


class ResumeMode(StrEnum):
    SAME_RESUME = "SAME_RESUME"
    JOB_SPECIFIC_RESUME = "JOB_SPECIFIC_RESUME"


class DataSource(StrEnum):
    """Where a profile fact came from. Resume-extracted facts start unverified."""

    MANUAL = "MANUAL"
    RESUME = "RESUME"


class EmploymentType(StrEnum):
    FULL_TIME = "FULL_TIME"
    PART_TIME = "PART_TIME"
    CONTRACT = "CONTRACT"
    INTERNSHIP = "INTERNSHIP"
    FREELANCE = "FREELANCE"


class RemotePreference(StrEnum):
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    REMOTE = "REMOTE"
    ANY = "ANY"


class Proficiency(StrEnum):
    BEGINNER = "BEGINNER"
    INTERMEDIATE = "INTERMEDIATE"
    ADVANCED = "ADVANCED"
    EXPERT = "EXPERT"


class ParseStatus(StrEnum):
    NOT_PARSED = "NOT_PARSED"
    PARSED = "PARSED"
    NO_TEXT = "NO_TEXT"  # e.g. a scanned PDF without a text layer
    FAILED = "FAILED"


class AnswerCategory(StrEnum):
    NOTICE_PERIOD = "NOTICE_PERIOD"
    SALARY = "SALARY"
    WORK_AUTHORIZATION = "WORK_AUTHORIZATION"
    RELOCATION = "RELOCATION"
    EXPERIENCE = "EXPERIENCE"
    LOCATION = "LOCATION"
    AVAILABILITY = "AVAILABILITY"
    CONTACT = "CONTACT"
    OTHER = "OTHER"


class AnswerSource(StrEnum):
    MANUAL = "MANUAL"
    PROFILE_SUGGESTION = "PROFILE_SUGGESTION"
    APPLICATION_PROMPT = "APPLICATION_PROMPT"  # asked when an application paused on an unknown question


class SourceKind(StrEnum):
    ATS_BOARD = "ATS_BOARD"            # public company job boards (Greenhouse, Lever, ...)
    AGGREGATOR_API = "AGGREGATOR_API"  # official job-search APIs/feeds (Adzuna, Jooble, ...)
    CAREERS_PAGE = "CAREERS_PAGE"      # schema.org JobPosting data on company career pages
    EMAIL_ALERTS = "EMAIL_ALERTS"      # job-alert emails in the user's own inbox (LinkedIn, Naukri, ...)


class SourceStatus(StrEnum):
    UNKNOWN = "UNKNOWN"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILING = "FAILING"


class ApplyChannel(StrEnum):
    ATS_FORM = "ATS_FORM"  # public application form on a supported ATS -> auto-apply candidate
    EMAIL = "EMAIL"        # "send your CV to ..." -> auto-apply by email
    ASSIST = "ASSIST"      # user-assisted: open the original listing and apply yourself


class WorkplaceType(StrEnum):
    REMOTE = "REMOTE"
    HYBRID = "HYBRID"
    ONSITE = "ONSITE"
    UNKNOWN = "UNKNOWN"


class JobStatus(StrEnum):
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"


class MatchStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    MATCHED = "MATCHED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    READY_TO_APPLY = "READY_TO_APPLY"
    APPLIED = "APPLIED"
    APPLICATION_FAILED = "APPLICATION_FAILED"
    DISMISSED = "DISMISSED"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"   # some sources failed, others succeeded
    FAILED = "FAILED"


class AtsType(StrEnum):
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    SMARTRECRUITERS = "smartrecruiters"
    WORKABLE = "workable"
    WORKDAY = "workday"            # found automatically; applying needs an account there, so you apply yourself
    CAREERS_PAGE = "careers_page"


def str_enum(enum_cls: type[StrEnum], name: str) -> SAEnum:
    """Portable enum column stored as VARCHAR + CHECK constraint (easy to migrate)."""
    return SAEnum(enum_cls, name=name, native_enum=False, length=32, validate_strings=True)
