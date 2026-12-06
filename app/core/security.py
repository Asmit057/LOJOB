"""Password hashing (Argon2id) and JWT access/refresh tokens."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

TokenType = Literal["access", "refresh", "verify_email", "reset_password"]

_hasher = PasswordHasher()
# Used to keep login timing similar whether or not the email exists.
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-real-password")


class TokenError(Exception):
    """Raised when a token is invalid, expired or of the wrong type."""


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_dummy() -> None:
    verify_password("x", _DUMMY_HASH)


def password_needs_rehash(hashed: str) -> bool:
    return _hasher.check_needs_rehash(hashed)


def _create_token(subject: uuid.UUID, token_type: TokenType, lifetime: timedelta, **extra: Any) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "type": token_type,
        "iat": now,
        "exp": now + lifetime,
        "jti": uuid.uuid4().hex,
        **extra,
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_access_token(user_id: uuid.UUID, version: int = 0) -> str:
    minutes = get_settings().ACCESS_TOKEN_EXPIRE_MINUTES
    return _create_token(user_id, "access", timedelta(minutes=minutes), tv=version)


def create_refresh_token(user_id: uuid.UUID, version: int = 0) -> str:
    days = get_settings().REFRESH_TOKEN_EXPIRE_DAYS
    return _create_token(user_id, "refresh", timedelta(days=days), tv=version)


def password_fingerprint(hashed_password: str) -> str:
    """Changes whenever the password changes, so a reset link works only once."""
    return hashlib.sha256(hashed_password.encode()).hexdigest()[:16]


def create_email_token(user_id: uuid.UUID, email: str) -> str:
    return _create_token(user_id, "verify_email", timedelta(days=3), email=email)


def create_reset_token(user_id: uuid.UUID, hashed_password: str) -> str:
    return _create_token(user_id, "reset_password", timedelta(hours=1), pw=password_fingerprint(hashed_password))


def decode_token(token: str, expected_type: TokenType) -> uuid.UUID:
    """Validate a token and return the user id it was issued for."""
    return uuid.UUID(decode_payload(token, expected_type)["sub"])


def token_version(token: str) -> int:
    """The user's token version when the token was issued (unverified read; call after decode_token)."""
    return int(jwt.decode(token, options={"verify_signature": False}).get("tv", 0))


def decode_payload(token: str, expected_type: TokenType) -> dict[str, Any]:
    """Validate a token and return its claims."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["exp", "iat", "sub", "type"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError("Invalid or expired token") from exc
    if payload.get("type") != expected_type:
        raise TokenError("Wrong token type")
    try:
        uuid.UUID(payload["sub"])
    except (ValueError, TypeError) as exc:
        raise TokenError("Invalid token subject") from exc
    return payload
