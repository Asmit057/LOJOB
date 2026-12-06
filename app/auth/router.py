from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import OAuth2PasswordRequestForm

from app.auth import service
from app.auth.account_mail import mailer_configured
from app.auth.schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageOut,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenPair,
    TokenRequest,
)
from app.core.config import get_settings
from app.core.dependencies import CurrentUser, DBSession
from app.core.rate_limit import limiter
from app.users.schemas import UserOut

router = APIRouter(prefix="/auth", tags=["Auth"])
_AUTH_LIMIT = get_settings().AUTH_RATE_LIMIT


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(_AUTH_LIMIT)
async def register(request: Request, payload: RegisterRequest, db: DBSession) -> UserOut:
    user = await service.register_user(db, payload, request)
    await service.send_verification(user, payload.full_name)   # best effort; you can resend from the dashboard
    return UserOut.from_user(user)


@router.post("/login", response_model=TokenPair)
@limiter.limit(_AUTH_LIMIT)
async def login(request: Request, payload: LoginRequest, db: DBSession) -> TokenPair:
    user = await service.authenticate(db, payload.email, payload.password, request)
    return service.issue_tokens(user)


@router.post("/token", response_model=TokenPair, include_in_schema=True,
             summary="OAuth2 password flow (used by the Swagger 'Authorize' button)")
@limiter.limit(_AUTH_LIMIT)
async def token(
    request: Request, form: Annotated[OAuth2PasswordRequestForm, Depends()], db: DBSession
) -> TokenPair:
    user = await service.authenticate(db, form.username.strip().lower(), form.password, request)
    return service.issue_tokens(user)


@router.post("/refresh", response_model=TokenPair)
@limiter.limit(_AUTH_LIMIT)
async def refresh(request: Request, payload: RefreshRequest, db: DBSession) -> TokenPair:
    return await service.refresh_tokens(db, payload.refresh_token)


@router.post("/verify-email", response_model=UserOut, summary="Confirm your email with the link we sent")
@limiter.limit(_AUTH_LIMIT)
async def verify_email(request: Request, payload: TokenRequest, db: DBSession) -> UserOut:
    return UserOut.from_user(await service.verify_email(db, payload.token, request))


@router.post("/resend-verification", response_model=MessageOut)
@limiter.limit("3/minute")
async def resend_verification(request: Request, user: CurrentUser) -> MessageOut:
    if user.email_verified_at is not None:
        return MessageOut(message="Your email is already confirmed")
    sent = await service.send_verification(user)
    if not sent and not mailer_configured():
        return MessageOut(ok=False, message="Email sending isn't set up on this server yet")
    return MessageOut(ok=sent, message=f"We sent a new link to {user.email}" if sent else "Sending failed, try later")


@router.post("/forgot-password", response_model=MessageOut, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit("5/hour")
async def forgot_password(request: Request, payload: ForgotPasswordRequest, db: DBSession) -> MessageOut:
    await service.forgot_password(db, payload.email, request)
    return MessageOut(message="If an account exists for that email, we sent a link to reset the password. "
                              "It works for 1 hour.")


@router.post("/reset-password", response_model=MessageOut)
@limiter.limit(_AUTH_LIMIT)
async def reset_password(request: Request, payload: ResetPasswordRequest, db: DBSession) -> MessageOut:
    await service.reset_password(db, payload.token, payload.new_password, request)
    return MessageOut(message="Password changed. Sign in with your new password.")
