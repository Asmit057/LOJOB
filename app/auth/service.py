import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.account_mail import reset_email, send_account_email, verification_email
from app.auth.schemas import RegisterRequest, TokenPair
from app.core.audit import record_audit
from app.core.config import get_settings
from app.core.security import (
    TokenError,
    create_access_token,
    create_email_token,
    create_refresh_token,
    create_reset_token,
    decode_payload,
    hash_password,
    password_fingerprint,
    password_needs_rehash,
    verify_password,
    verify_password_dummy,
)
from app.database.models import CandidateProfile, JobPreference, User, UserJobSettings
from app.job_sources.seed_companies import seed_companies
from app.settings.defaults import DEFAULT_JOB_PREFERENCES, DEFAULT_USER_JOB_SETTINGS, default_match_weights

_invalid_credentials = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Incorrect email or password",
    headers={"WWW-Authenticate": "Bearer"},
)


def issue_tokens(user: User) -> TokenPair:
    return TokenPair(
        access_token=create_access_token(user.id, user.token_version),
        refresh_token=create_refresh_token(user.id, user.token_version),
        expires_in=get_settings().ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == email))


async def register_user(db: AsyncSession, data: RegisterRequest, request: Request | None = None) -> User:
    if await get_user_by_email(db, data.email) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")

    user = User(email=data.email, hashed_password=hash_password(data.password),
                terms_accepted_at=datetime.now(UTC), token_version=0)
    db.add(user)
    await db.flush()

    # Every user gets their own profile, preferences and settings rows (initial defaults).
    db.add(CandidateProfile(user_id=user.id, full_name=data.full_name, contact_email=data.email))
    db.add(JobPreference(user_id=user.id, **{k: (list(v) if isinstance(v, list) else v)
                                            for k, v in DEFAULT_JOB_PREFERENCES.items()}))
    db.add(UserJobSettings(user_id=user.id, match_weights=default_match_weights(), **DEFAULT_USER_JOB_SETTINGS))
    # Start with a list of companies whose public job boards have India/remote roles (editable).
    await seed_companies(db, user.id)
    record_audit(db, action="auth.register", user_id=user.id, entity_type="user", entity_id=user.id,
                 request=request)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists") from None
    return user


async def authenticate(db: AsyncSession, email: str, password: str, request: Request | None = None) -> User:
    user = await get_user_by_email(db, email)
    if user is None:
        verify_password_dummy()
        record_audit(db, action="auth.login_failed", details={"reason": "unknown_email"}, request=request)
        await db.commit()
        raise _invalid_credentials
    if not verify_password(password, user.hashed_password):
        record_audit(db, action="auth.login_failed", user_id=user.id, details={"reason": "bad_password"},
                     request=request)
        await db.commit()
        raise _invalid_credentials
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is disabled")

    if password_needs_rehash(user.hashed_password):
        user.hashed_password = hash_password(password)
    user.last_login_at = datetime.now(UTC)
    record_audit(db, action="auth.login", user_id=user.id, request=request)
    await db.commit()
    return user


async def refresh_tokens(db: AsyncSession, refresh_token: str) -> TokenPair:
    try:
        payload = decode_payload(refresh_token, "refresh")
    except TokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token") from None
    user = await db.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active or int(payload.get("tv", 0)) != user.token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    return issue_tokens(user)


# ---------------------------------------------------------------- email verification
async def send_verification(user: User, name: str | None = None) -> bool:
    link = f"{get_settings().APP_BASE_URL.rstrip('/')}/verify-email?token={create_email_token(user.id, user.email)}"
    subject, body = verification_email(name or "", link)
    return await send_account_email(user.email, subject, body, link=link)


async def verify_email(db: AsyncSession, token: str, request: Request | None = None) -> User:
    try:
        payload = decode_payload(token, "verify_email")
    except TokenError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired") from None
    user = await db.get(User, uuid.UUID(payload["sub"]))
    if user is None or payload.get("email") != user.email:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired")
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(UTC)
        record_audit(db, action="auth.email_verified", user_id=user.id, request=request)
        await db.commit()
    return user


# ---------------------------------------------------------------- passwords
async def forgot_password(db: AsyncSession, email: str, request: Request | None = None) -> None:
    """Always behaves the same, whether or not the account exists (no account discovery)."""
    user = await get_user_by_email(db, email)
    if user is None or not user.is_active:
        return
    link = f"{get_settings().APP_BASE_URL.rstrip('/')}/reset-password?token=" \
           f"{create_reset_token(user.id, user.hashed_password)}"
    subject, body = reset_email(link)
    await send_account_email(user.email, subject, body, link=link)
    record_audit(db, action="auth.password_reset_requested", user_id=user.id, request=request)
    await db.commit()


def _set_password(user: User, new_password: str) -> None:
    user.hashed_password = hash_password(new_password)
    user.token_version = (user.token_version or 0) + 1   # signs out every existing session


async def reset_password(db: AsyncSession, token: str, new_password: str, request: Request | None = None) -> None:
    try:
        payload = decode_payload(token, "reset_password")
    except TokenError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This reset link is invalid or has expired") from None
    user = await db.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active or payload.get("pw") != password_fingerprint(user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This reset link is invalid, expired or already used")
    _set_password(user, new_password)
    if user.email_verified_at is None:   # the link proved access to the inbox
        user.email_verified_at = datetime.now(UTC)
    record_audit(db, action="auth.password_reset", user_id=user.id, request=request)
    await db.commit()


async def change_password(db: AsyncSession, user: User, current: str, new: str,
                          request: Request | None = None) -> TokenPair:
    if not verify_password(current, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Your current password is not correct")
    _set_password(user, new)
    record_audit(db, action="auth.password_changed", user_id=user.id, request=request)
    await db.commit()
    return issue_tokens(user)   # this session continues; all others are signed out
