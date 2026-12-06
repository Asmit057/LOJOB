from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import TokenError, decode_token, token_version
from app.database.models.user import User
from app.database.session import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{get_settings().API_V1_PREFIX}/auth/token")

_credentials_error = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    try:
        user_id = decode_token(token, "access")
    except TokenError:
        raise _credentials_error from None
    user = await db.get(User, user_id)
    if user is None or not user.is_active or token_version(token) != user.token_version:
        raise _credentials_error   # a password change/reset signs out every earlier session
    return user


async def get_admin_user(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.email.lower() not in get_settings().admin_emails:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only")
    return user


DBSession = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(get_admin_user)]
