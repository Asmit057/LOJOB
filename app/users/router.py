from fastapi import APIRouter, HTTPException, Request, Response, status

from app.auth import service as auth_service
from app.auth.schemas import ChangePasswordRequest, DeleteAccountRequest, TokenPair
from app.core.audit import record_audit
from app.core.dependencies import CurrentUser, DBSession
from app.core.rate_limit import limiter
from app.core.security import verify_password
from app.resumes.storage import get_storage
from app.users.account import delete_account, export_data
from app.users.schemas import UserOut

router = APIRouter(prefix="/users", tags=["Users"])


@router.get("/me", response_model=UserOut)
async def read_me(user: CurrentUser) -> UserOut:
    return UserOut.from_user(user)


@router.post("/me/change-password", response_model=TokenPair,
             summary="Change your password (signs out your other sessions)")
@limiter.limit("10/hour")
async def change_password(request: Request, payload: ChangePasswordRequest, user: CurrentUser,
                          db: DBSession) -> TokenPair:
    return await auth_service.change_password(db, user, payload.current_password, payload.new_password, request)


@router.get("/me/export", summary="Download all your data (ZIP: JSON + your resume files)",
            response_class=Response, responses={200: {"content": {"application/zip": {}}}})
@limiter.limit("5/hour")
async def export_my_data(request: Request, user: CurrentUser, db: DBSession) -> Response:
    data = await export_data(db, user, get_storage())
    record_audit(db, action="account.export", user_id=user.id, request=request)
    await db.commit()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="lojob-my-data.zip"'})


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete your account and all your data (cannot be undone)")
@limiter.limit("5/hour")
async def delete_me(request: Request, payload: DeleteAccountRequest, user: CurrentUser, db: DBSession) -> None:
    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Your password is not correct")
    user_id = user.id
    await delete_account(db, user_id, get_storage())
    record_audit(db, action="account.deleted", details={"user_id": str(user_id)}, request=request)
    await db.commit()
