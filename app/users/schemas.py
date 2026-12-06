import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.core.config import get_settings


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
    email_verified: bool = False
    terms_accepted_at: datetime | None = None
    is_admin: bool = False

    @classmethod
    def from_user(cls, user: object) -> "UserOut":
        out = cls.model_validate(user)
        out.email_verified = getattr(user, "email_verified_at", None) is not None
        out.is_admin = out.email.lower() in get_settings().admin_emails
        return out
