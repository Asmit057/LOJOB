"""Initial values for a new user's settings.

These are only the starting point written to the database at registration.
Application logic always reads the user's stored row, never these constants.
"""

from typing import Any

from app.database.models.enums import ApprovalMode, EmploymentType, RemotePreference, ResumeMode

MATCH_WEIGHT_KEYS = ("skills", "experience", "semantic", "location", "employment_type", "salary")

DEFAULT_MATCH_WEIGHTS: dict[str, int] = {
    "skills": 40,
    "experience": 20,
    "semantic": 20,
    "location": 10,
    "employment_type": 5,
    "salary": 5,
}

DEFAULT_USER_JOB_SETTINGS: dict[str, Any] = {
    "job_filtering_enabled": False,
    "minimum_match_score": 60,
    "daily_limit_enabled": True,
    "daily_application_limit": 50,
    "approval_mode": ApprovalMode.AUTO,
    "hybrid_auto_apply_min_score": 80,
    "duplicate_prevention": True,
    "duplicate_window_days": 90,
    "resume_mode": ResumeMode.JOB_SPECIFIC_RESUME,
    "automation_paused": False,
    "search_interval_minutes": 120,
    # Master switch for automatic submission. Off = nothing is submitted without your approval.
    "auto_apply_enabled": True,
    # Safety rule in every mode: jobs scored on thin information (LOW confidence) wait for your approval.
    "require_approval_low_confidence": True,
    # Responsible use: at most this many applications to one company per day (null = no per-company cap).
    "per_company_daily_limit": 3,
    # Day boundaries for the daily limit.
    "timezone": "Asia/Kolkata",
    # Safety default: forms are filled and screenshotted but NOT submitted until you switch this off.
    "dry_run_mode": True,
    # Write a cover letter for each job (used in applications and in job alerts).
    "cover_letter_enabled": True,
    # Answer extra screening questions from verified data (never salary, visa or personal questions).
    "smart_answers_enabled": True,
}

# HYBRID mode: an eligible job is submitted automatically only if it passes all of these; otherwise it waits
# for approval. (hybrid_auto_apply_min_score above is the score rule.)
DEFAULT_HYBRID_RULES: dict[str, Any] = {
    "min_confidence": "MEDIUM",                 # LOW / MEDIUM / HIGH
    "approval_channels": [],                    # e.g. ["EMAIL"]: always ask before emailing an application
    "approval_companies": [],                   # always ask for these companies
    "approval_if_missing_required_skills": True,
    "approval_if_remote_abroad": True,          # remote roles limited to another country (US/UK/...)
}

DEFAULT_JOB_PREFERENCES: dict[str, Any] = {
    "desired_titles": [],
    "preferred_locations": [],
    "markets": ["IN", "REMOTE"],
    # Remote roles open only to people in these countries are also accepted (on-site roles there are not).
    "remote_countries": ["US", "GB", "DE", "FR"],
    "remote_preference": RemotePreference.ANY,
    "employment_types": [EmploymentType.FULL_TIME.value],
    "min_salary": None,
    "salary_currency": "INR",
    "keywords": [],
    "excluded_keywords": [],
    "excluded_companies": [],
}


DEFAULT_NOTIFICATION_SETTINGS: dict[str, Any] = {
    "email_enabled": True,              # delivered only if a mailer is configured (system SMTP or your own)
    "email_types": ["DAILY_SUMMARY", "HIGH_MATCH", "APPLICATION_SUBMITTED", "APPLICATION_FAILED",
                    "ACTION_REQUIRED", "INTERVIEW", "STATUS_UPDATE"],
    "high_match_threshold": 80,
    "daily_summary_enabled": True,
    "inbox_tracking_enabled": True,     # read company replies (read-only) and suggest status updates
    # Job alerts: matching jobs that can't be applied to automatically (LinkedIn/Naukri/Workday, CAPTCHA, ...)
    # are sent to you with their link and a cover letter, so you can apply in a minute.
    "job_alerts_enabled": True,
    "job_alert_channels": ["EMAIL"],    # EMAIL and/or WHATSAPP
    "job_alert_min_score": 60,
    "job_alert_max_jobs": 10,           # per alert message
    # Also sent to your WhatsApp (if connected): "You applied on <date> for the role <title> at <company>".
    "whatsapp_types": ["APPLICATION_SUBMITTED", "INTERVIEW"],
}


def default_notification_settings() -> dict[str, Any]:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_NOTIFICATION_SETTINGS.items()}


def default_match_weights() -> dict[str, int]:
    return dict(DEFAULT_MATCH_WEIGHTS)


def default_hybrid_rules() -> dict[str, Any]:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_HYBRID_RULES.items()}
