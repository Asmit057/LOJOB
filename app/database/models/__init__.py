"""Import every model here so Alembic autogenerate and relationship resolution see them."""

from app.database.models.answer_bank import AnswerBankEntry
from app.database.models.applications import Application, ApplicationLog
from app.database.models.audit import AuditLog
from app.database.models.generated_resume import GeneratedResume
from app.database.models.jobs import (
    DiscoveryRun,
    EmailIntegration,
    Job,
    JobMatch,
    JobSkill,
    JobSource,
    TrackedCompany,
    UserSourceConfig,
    WhatsAppIntegration,
)
from app.database.models.notifications import Notification, NotificationType
from app.database.models.profile import (
    CandidateProfile,
    CandidateSkill,
    Certification,
    Education,
    Experience,
    Project,
)
from app.database.models.resume import Resume
from app.database.models.scheduler import SchedulerState
from app.database.models.settings import DailyApplicationCounter, JobPreference, UserJobSettings
from app.database.models.user import User

__all__ = [
    "AnswerBankEntry",
    "Application",
    "ApplicationLog",
    "AuditLog",
    "CandidateProfile",
    "CandidateSkill",
    "Certification",
    "DailyApplicationCounter",
    "DiscoveryRun",
    "Education",
    "EmailIntegration",
    "Experience",
    "GeneratedResume",
    "Job",
    "JobMatch",
    "JobPreference",
    "JobSkill",
    "JobSource",
    "Notification",
    "NotificationType",
    "Project",
    "Resume",
    "SchedulerState",
    "TrackedCompany",
    "User",
    "UserJobSettings",
    "UserSourceConfig",
    "WhatsAppIntegration",
]
