from __future__ import annotations

import secrets
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import settings
from ..core.dependencies import get_current_user
from ..core.rate_limit import get_client_ip, rate_limit_dependency
from ..core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    REFRESH_COOKIE_NAME,
    clear_auth_cookies,
    generate_csrf_token,
    set_auth_cookies,
)
from ..database import get_db
from ..models.user import User
from ..schemas.auth import (
    AuthResponse,
    EmailTokenConfirmRequest,
    LoginRequest,
    RegisterRequest,
    SessionInfoResponse,
    UserPublicResponse,
)
from ..services.auth_service import AuthService
from ..services.notification_service import dispatch_async_task
from ..tasks.email_tasks import send_welcome_email_task

router = APIRouter(prefix="/api/auth", tags=["auth"])


class OptionalRefreshBody(BaseModel):
    refresh_token: Optional[str] = None


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_dependency("auth_register", limit=5, window_seconds=60))],
)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    service = AuthService(db)
    user, access_token, refresh_token, verify_token = service.register_user(
        payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    csrf_token = set_auth_cookies(response, access_token, refresh_token)

    verify_url = f"{settings.frontend_url.rstrip('/')}/verify-email?token={verify_token}"
    dispatch_async_task(
        background_tasks,
        send_welcome_email_task,
        user.email,
        user.full_name,
        verify_url,
    )

    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        access_token=access_token,
        csrf_token=csrf_token,
    )


@router.post(
    "/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("auth_login", limit=10, window_seconds=60))],
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    service = AuthService(db)
    user, access_token, refresh_token = service.login_user(
        payload,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    csrf_token = set_auth_cookies(response, access_token, refresh_token)
    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        access_token=access_token,
        csrf_token=csrf_token,
    )


@router.post(
    "/refresh",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("auth_refresh", limit=20, window_seconds=60))],
)
def refresh_session(
    request: Request,
    response: Response,
    body: Optional[OptionalRefreshBody] = None,
    db: Session = Depends(get_db),
):
    cookie_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    raw_refresh = (body.refresh_token if body and body.refresh_token else None) or cookie_refresh

    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token missing.",
        )

    # If authenticating refresh via cookie, verify CSRF token
    if cookie_refresh and not (body and body.refresh_token):
        cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
        header_csrf = request.headers.get(CSRF_HEADER_NAME)
        if (
            not cookie_csrf
            or not header_csrf
            or not secrets.compare_digest(cookie_csrf, header_csrf)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token missing or invalid",
            )

    service = AuthService(db)
    user, new_access, new_refresh = service.refresh_tokens(
        raw_refresh,
        ip_address=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    csrf_token = set_auth_cookies(response, new_access, new_refresh)
    return AuthResponse(
        user=UserPublicResponse.model_validate(user),
        access_token=new_access,
        csrf_token=csrf_token,
    )


@router.post("/logout", status_code=status.HTTP_200_OK)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_refresh:
        cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
        header_csrf = request.headers.get(CSRF_HEADER_NAME)
        if cookie_csrf and header_csrf and secrets.compare_digest(cookie_csrf, header_csrf):
            AuthService(db).logout_current_session(raw_refresh)
    clear_auth_cookies(response)
    return {"message": "Logged out successfully"}


@router.post("/logout-all", status_code=status.HTTP_200_OK)
def logout_all_sessions(
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    revoked = AuthService(db).logout_all_sessions(current_user.id)
    clear_auth_cookies(response)
    return {"message": "All active sessions have been terminated", "revoked_sessions": revoked}


@router.get("/me", response_model=UserPublicResponse, status_code=status.HTTP_200_OK)
def get_me(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
):
    if not request.cookies.get(CSRF_COOKIE_NAME):
        csrf = generate_csrf_token()
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=csrf,
            httponly=False,
            secure=bool(settings.cookie_secure),
            samesite=settings.cookie_samesite or "lax",
            max_age=settings.refresh_token_expire_days * 86400,
            path="/",
            domain=settings.cookie_domain,
        )
    return UserPublicResponse.model_validate(current_user)


@router.get("/sessions", response_model=list[SessionInfoResponse], status_code=status.HTTP_200_OK)
def list_my_sessions(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    return AuthService(db).list_sessions(current_user.id, current_refresh_token=raw_refresh)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_200_OK)
def revoke_my_session(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    AuthService(db).revoke_session(current_user.id, session_id)
    return {"message": "Session terminated"}


@router.post("/verify-email", response_model=UserPublicResponse, status_code=status.HTTP_200_OK)
def verify_email_token(
    payload: EmailTokenConfirmRequest,
    db: Session = Depends(get_db),
):
    user = AuthService(db).confirm_email_token(payload.token)
    return UserPublicResponse.model_validate(user)
