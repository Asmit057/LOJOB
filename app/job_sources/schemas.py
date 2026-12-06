import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from app.database.models.enums import AtsType, SourceKind, SourceStatus


class SourceOut(BaseModel):
    key: str
    name: str
    kind: SourceKind
    description: str
    auto_apply_supported: bool = Field(description="False = jobs from here are applied to by you (user-assisted)")
    enabled: bool
    auto_apply_enabled: bool = Field(description="Your switch: allow automatic submission for this source")
    configured: bool
    configuration_hint: str | None
    health: SourceStatus
    last_success_at: datetime | None
    last_error: str | None
    your_last_run_at: datetime | None
    your_last_status: str | None
    your_last_job_count: int | None


class SourceUpdate(BaseModel):
    enabled: bool | None = Field(default=None, description="Discover jobs from this source")
    auto_apply_enabled: bool | None = Field(
        default=None, description="Allow automatic submission for jobs from this source (false = always ask you)")

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.enabled is None and self.auto_apply_enabled is None:
            raise ValueError("Provide enabled and/or auto_apply_enabled")
        return self


class CompanyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    ats_type: AtsType
    board_token: str | None = Field(default=None, min_length=1, max_length=255, pattern=r"^[\w.%/-]+$")
    careers_url: HttpUrl | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.ats_type == AtsType.CAREERS_PAGE:
            if not self.careers_url:
                raise ValueError("careers_url is required for careers_page companies")
            self.board_token = None
        elif not self.board_token:
            raise ValueError("board_token is required for ATS boards (e.g. 'gitlab' for boards.greenhouse.io/gitlab)")
        return self


class CompanyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool | None = None


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    ats_type: str
    board_token: str | None
    careers_url: str | None
    enabled: bool
    is_seeded: bool
    status: str
    last_checked_at: datetime | None
    last_job_count: int | None
    last_error: str | None


class DetectRequest(BaseModel):
    careers_url: HttpUrl


class DetectedBoard(BaseModel):
    ats_type: str
    board_token: str


class DetectResult(BaseModel):
    careers_url: str
    boards: list[DetectedBoard]
    job_postings_on_page: int = Field(description="schema.org JobPosting entries found on the page itself")
    message: str


class EmailIntegrationIn(BaseModel):
    imap_host: str = Field(min_length=3, max_length=255, examples=["imap.gmail.com"])
    imap_port: int = Field(default=993, ge=1, le=65535)
    username: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=500, description="An app password (Gmail: Google Account > "
                                                                     "Security > App passwords). Stored encrypted.")
    folder: str = Field(default="INBOX", min_length=1, max_length=255)
    lookback_days: int = Field(default=7, ge=1, le=60)
    enabled: bool = True
    smtp_host: str | None = Field(default=None, max_length=255, examples=["smtp.gmail.com"],
                                  description="Needed only for 'email your CV' applications")
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_security: Literal["SSL", "STARTTLS"] = "SSL"
    send_enabled: bool = Field(default=False, description="Allow sending application emails from this account")


class EmailIntegrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    imap_host: str
    imap_port: int
    username: str
    folder: str
    lookback_days: int
    enabled: bool
    smtp_host: str | None
    smtp_port: int
    smtp_security: str
    send_enabled: bool
    password_set: bool = True
    last_checked_at: datetime | None
    last_error: str | None
