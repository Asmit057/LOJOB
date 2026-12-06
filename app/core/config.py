"""Environment-based application configuration.

Only infrastructure/runtime settings live here. Per-user preferences (match score,
limits, approval mode, resume mode, ...) are stored in the database, never here.
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class AIConfig:
    provider: str
    api_key: str
    base_url: str | None
    model: str
    embedding_model: str | None
    requests_per_minute: int
    timeout: float
    similarity_range: tuple[float, float]   # cosine of "unrelated" and "strongly related" texts for this model


# Free plans: Gemini (Google AI Studio key) and Groq both speak the OpenAI API. Limits change: check your console.
AI_PRESETS: dict[str, dict[str, Any]] = {
    "openai": {"base_url": None, "model": "gpt-4o-mini", "embedding": "text-embedding-3-small", "rpm": 0,
               "similarity_range": (0.15, 0.60)},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-flash-latest",
               "embedding": "gemini-embedding-001", "rpm": 8, "similarity_range": (0.55, 0.85)},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "embedding": None,
             "rpm": 25, "similarity_range": (0.15, 0.60)},
    "custom": {"base_url": None, "model": "", "embedding": None, "rpm": 0, "similarity_range": (0.15, 0.60)},
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "LOJOB"
    APP_ENV: str = "development"
    LOG_FORMAT: str = Field(default="text", pattern="^(text|json)$")
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = "postgresql+asyncpg://jobsearcher:jobsearcher@localhost:5432/jobsearcher"
    DATABASE_ECHO: bool = False
    REDIS_URL: str = "redis://localhost:6379/0"

    JWT_SECRET_KEY: str = Field(min_length=32)
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, ge=1)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1)

    FIELD_ENCRYPTION_KEY: str

    CORS_ORIGINS: list[str] = ["http://localhost:4200"]

    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_STORAGE_URI: str = "memory://"
    AUTH_RATE_LIMIT: str = "10/minute"

    STORAGE_BACKEND: str = Field(default="local", pattern="^(local|s3)$")
    STORAGE_DIR: str = "./storage"
    # S3 (production): files are encrypted with FIELD_ENCRYPTION_KEY *before* upload; credentials come from the
    # usual AWS chain (IAM role on ECS/EC2, or AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY).
    S3_BUCKET: str | None = None
    S3_PREFIX: str = "lojob/"
    S3_REGION: str | None = None
    S3_ENDPOINT_URL: str | None = None
    MAX_RESUME_SIZE_MB: int = Field(default=5, ge=1, le=50)

    # AI provider (optional; free options: AI_PROVIDER=gemini or groq). Without a key everything falls back to
    # local rules + TF-IDF. AI_PROVIDER picks sensible defaults; AI_BASE_URL / AI_MODEL / AI_EMBEDDING_MODEL
    # override them (any OpenAI-compatible server works with AI_PROVIDER=custom).
    AI_PROVIDER: str = Field(default="", pattern="^(|openai|gemini|groq|custom)$")
    AI_API_KEY: str | None = None
    AI_BASE_URL: str | None = None
    AI_MODEL: str | None = None
    AI_EMBEDDING_MODEL: str | None = None      # "none" turns embeddings off (Groq has none)
    AI_REQUESTS_PER_MINUTE: int | None = Field(default=None, ge=0)   # free tiers are rate-limited; 0 = no limit
    # Older names, still honoured (AI_PROVIDER=openai with AI_API_KEY is the same thing).
    OPENAI_API_KEY: str | None = None
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_TIMEOUT_SECONDS: float = Field(default=60, gt=0)
    AI_MAX_RESUME_CHARS: int = Field(default=30_000, ge=1000)
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    AI_JD_ANALYSIS_MAX_PER_RUN: int = Field(default=50, ge=0, description="LLM job-description analyses per run")
    AI_EMBEDDINGS_MAX_PER_RUN: int = Field(default=2000, ge=0)

    # Job sources. Aggregator APIs are skipped (NOT_CONFIGURED) until their free keys are set.
    ADZUNA_APP_ID: str | None = None
    ADZUNA_APP_KEY: str | None = None
    ADZUNA_COUNTRY: str = "in"
    JOOBLE_API_KEY: str | None = None
    CONNECTOR_USER_AGENT: str = "LOJOBBot/0.1 (personal job search tool; respects robots.txt)"
    CONNECTOR_TIMEOUT_SECONDS: float = Field(default=20, gt=0)
    CONNECTOR_RUN_TIMEOUT_SECONDS: float = Field(default=300, gt=0)
    CONNECTOR_MAX_RETRIES: int = Field(default=3, ge=0, le=6)
    CONNECTOR_BACKOFF_SECONDS: float = Field(default=1.0, ge=0)
    CONNECTOR_MIN_REQUEST_INTERVAL_SECONDS: float = Field(default=0.5, ge=0)
    CONNECTOR_MAX_DETAIL_FETCHES: int = Field(default=40, ge=0)
    DISCOVERY_MAX_JOB_AGE_DAYS: int = Field(default=45, ge=1)
    # Responsible-use ceiling that applies even when a user turns their daily limit off.
    HARD_DAILY_APPLICATION_CAP: int = Field(default=100, ge=1)

    # Auto-apply browser
    APPLY_HEADLESS: bool = True
    APPLY_PAGE_TIMEOUT_SECONDS: float = Field(default=45, gt=0)
    APPLY_CONFIRMATION_TIMEOUT_SECONDS: float = Field(default=20, gt=0)
    APPLY_MAX_PER_RUN: int = Field(default=10, ge=1, le=100)
    # Assisted mode opens a visible browser on this machine (works when the API runs on your desktop).
    APPLY_ALLOW_ASSISTED_BROWSER: bool = True
    APPLY_ASSIST_WAIT_MINUTES: float = Field(default=15, gt=0, le=120)

    # Notifications by email: a system SMTP account if set; otherwise your own email integration (if sending is on).
    NOTIFY_SMTP_HOST: str | None = None
    NOTIFY_SMTP_PORT: int = 465
    NOTIFY_SMTP_SECURITY: str = "SSL"
    NOTIFY_SMTP_USERNAME: str | None = None
    NOTIFY_SMTP_PASSWORD: str | None = None
    NOTIFY_FROM_ADDRESS: str | None = None

    # Background automation. "inprocess": the API runs the scheduler itself (desktop); "celery": Celery beat +
    # worker do it (Docker/production); "off": nothing runs automatically.
    SCHEDULER_MODE: str = Field(default="inprocess", pattern="^(inprocess|celery|off)$")
    SCHEDULER_TICK_SECONDS: float = Field(default=60, ge=5)
    APPLY_RUN_INTERVAL_MINUTES: int = Field(default=60, ge=5)
    INBOX_SCAN_INTERVAL_MINUTES: int = Field(default=360, ge=15)
    DAILY_SUMMARY_HOUR: int = Field(default=8, ge=0, le=23)

    # Public address of this site, used for links in emails (verification, password reset, job alerts).
    APP_BASE_URL: str = "http://localhost:8000"
    # Shown on the Privacy and Terms pages so people can reach you (set before going public).
    CONTACT_EMAIL: str | None = None
    # These accounts can open the admin page (comma-separated emails).
    ADMIN_EMAILS: str = ""

    # The built Angular dashboard, served by the API at "/" when present.
    FRONTEND_DIST: str = "frontend/dist/frontend/browser"

    @field_validator("FIELD_ENCRYPTION_KEY")
    @classmethod
    def _valid_fernet_key(cls, value: str) -> str:
        try:
            Fernet(value.encode())
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                "FIELD_ENCRYPTION_KEY must be a Fernet key "
                "(python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\")"
            ) from exc
        return value

    def ai(self) -> "AIConfig | None":
        """The resolved AI provider, or None when no key is configured."""
        provider = self.AI_PROVIDER or ("openai" if self.OPENAI_API_KEY else "")
        key = self.AI_API_KEY or (self.OPENAI_API_KEY if provider == "openai" else None)
        if not provider or not key:
            return None
        preset = AI_PRESETS.get(provider, AI_PRESETS["custom"])
        openai_names = provider == "openai"
        model = self.AI_MODEL or (self.OPENAI_MODEL if openai_names else None) or preset["model"]
        embedding = (self.AI_EMBEDDING_MODEL or (self.OPENAI_EMBEDDING_MODEL if openai_names else None)
                     or preset["embedding"])
        if embedding and embedding.lower() == "none":
            embedding = None
        rpm = self.AI_REQUESTS_PER_MINUTE if self.AI_REQUESTS_PER_MINUTE is not None else preset["rpm"]
        return AIConfig(provider=provider, api_key=key, base_url=self.AI_BASE_URL or preset["base_url"],
                        model=model or "", embedding_model=embedding, requests_per_minute=rpm or 0,
                        timeout=self.OPENAI_TIMEOUT_SECONDS,
                        similarity_range=preset["similarity_range"])

    @property
    def admin_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.ADMIN_EMAILS.split(",") if e.strip()}

    @property
    def max_resume_size_bytes(self) -> int:
        return self.MAX_RESUME_SIZE_MB * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
