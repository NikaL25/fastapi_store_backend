from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response, status
from sqlalchemy.orm import Session

from ..config import settings
from ..core.dependencies import get_current_user
from ..core.rate_limit import get_client_ip, rate_limit_dependency
from ..core.security import set_auth_cookies
from ..database import get_db
from ..models.user import User
from ..schemas.profile import (
    ChangePasswordRequest,
    ProfileSummaryResponse,
    RequestEmailChangeRequest,
    UpdateProfileRequest,
)
from ..services.notification_service import dispatch_async_task
from ..services.profile_service import ProfileService
from ..tasks.email_tasks import send_email_change_task

router = APIRouter(prefix="/api/profile", tags=["profile"])


@router.get("", response_model=ProfileSummaryResponse, status_code=status.HTTP_200_OK)
def get_my_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ProfileService(db).get_profile_summary(current_user)


@router.put("", response_model=ProfileSummaryResponse, status_code=status.HTTP_200_OK)
def update_my_profile(
    payload: UpdateProfileRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return ProfileService(db).update_profile(current_user, payload)


@router.post(
    "/change-email",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("profile_email", limit=5, window_seconds=60))],
)
def request_email_change(
    payload: RequestEmailChangeRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user, raw_token = ProfileService(db).request_email_change(
        current_user,
        payload,
        ip_address=get_client_ip(request),
    )
    confirm_url = f"{settings.frontend_url.rstrip('/')}/verify-email?token={raw_token}"
    dispatch_async_task(
        background_tasks,
        send_email_change_task,
        payload.new_email,
        user.full_name,
        confirm_url,
    )
    response_body: dict[str, str] = {
        "message": (
            f"A confirmation link has been sent to {payload.new_email}. "
            "Your email will update once confirmed."
        ),
        "pending_email": payload.new_email,
    }
    # In local development without SMTP configured, include confirmation token for testing UX
    if settings.app_env != "production" and not settings.smtp_host:
        response_body["dev_confirmation_token"] = raw_token
        response_body["dev_confirm_url"] = confirm_url
    return response_body


@router.post(
    "/change-password",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("profile_password", limit=5, window_seconds=60))],
)
def change_my_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    access_token, refresh_token = ProfileService(db).change_password(
        current_user,
        payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    csrf_token = set_auth_cookies(response, access_token, refresh_token)
    return {
        "message": "Password updated successfully. Other active sessions were signed out.",
        "access_token": access_token,
        "csrf_token": csrf_token,
    }
