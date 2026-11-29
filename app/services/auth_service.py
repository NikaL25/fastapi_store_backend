from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..core.security import (
    DUMMY_PASSWORD_HASH,
    create_access_token,
    create_refresh_token,
    decode_jwt_token,
    hash_password,
    hash_token,
    verify_password,
)
from ..models.audit import AuditLog
from ..models.user import User, UserRole
from ..repositories.user_repository import UserRepository
from ..schemas.auth import LoginRequest, RegisterRequest, SessionInfoResponse


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)

    def register_user(
        self,
        data: RegisterRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> tuple[User, str, str, str]:
        """
        Register a new USER (never ADMIN) and issue initial session tokens.
        Returns (user, access_token, refresh_token, raw_email_verification_token).
        """
        existing = self.user_repo.get_by_email(data.email, include_deleted=True)
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email address already exists.",
            )

        raw_verify_token = secrets.token_urlsafe(32)
        user = User(
            email=data.email,
            full_name=data.full_name,
            password_hash=hash_password(data.password),
            role=UserRole.USER,
            is_active=True,
            is_email_verified=False,
            email_action_token_hash=hash_token(raw_verify_token),
            email_action_expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
        self.db.add(user)
        self.db.flush()

        access_token, _ = create_access_token(user.id, user.role.value)
        refresh_token, jti, refresh_exp = create_refresh_token(user.id)
        self.user_repo.create_refresh_token(
            user_id=user.id,
            jti=jti,
            token_hash=hash_token(refresh_token),
            expires_at=refresh_exp,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        self.db.add(
            AuditLog(
                actor_user_id=user.id,
                action="USER_REGISTERED",
                entity_type="user",
                entity_id=str(user.id),
                ip_address=ip_address,
            )
        )
        self.db.commit()
        self.db.refresh(user)
        return user, access_token, refresh_token, raw_verify_token

    def login_user(
        self,
        data: LoginRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> tuple[User, str, str]:
        user = self.user_repo.get_by_email(data.email, include_deleted=True)
        if user is None:
            # Constant-time protection against email enumeration timing attacks
            verify_password(data.password, DUMMY_PASSWORD_HASH)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        if user.is_deleted or not user.is_active:
            verify_password(data.password, DUMMY_PASSWORD_HASH)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This account has been deactivated.",
            )

        if not verify_password(data.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )

        access_token, _ = create_access_token(user.id, user.role.value)
        refresh_token, jti, refresh_exp = create_refresh_token(user.id)
        self.user_repo.create_refresh_token(
            user_id=user.id,
            jti=jti,
            token_hash=hash_token(refresh_token),
            expires_at=refresh_exp,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        self.db.commit()
        self.db.refresh(user)
        return user, access_token, refresh_token

    def refresh_tokens(
        self,
        raw_refresh_token: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> tuple[User, str, str]:
        payload = decode_jwt_token(raw_refresh_token, expected_type="refresh")
        jti = payload.get("jti", "")
        user_id = int(payload["sub"])

        stored = self.user_repo.get_refresh_token_by_jti(jti)
        now = datetime.now(timezone.utc)

        if stored is None or stored.token_hash != hash_token(raw_refresh_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh session.",
            )

        if stored.revoked_at is not None:
            # Token reuse detected! Revoke all active sessions for safety.
            self.user_repo.revoke_all_user_sessions(user_id)
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh session was already used or revoked. All sessions terminated.",
            )

        expires_utc = (
            stored.expires_at
            if stored.expires_at.tzinfo is not None
            else stored.expires_at.replace(tzinfo=timezone.utc)
        )
        if expires_utc <= now:
            stored.revoked_at = now
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh session expired.",
            )

        user = self.user_repo.get_by_id(user_id, include_deleted=False)
        if user is None or not user.is_active:
            stored.revoked_at = now
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account inactive.",
            )

        # Rotate refresh token atomically
        new_access, _ = create_access_token(user.id, user.role.value)
        new_refresh, new_jti, new_exp = create_refresh_token(user.id)

        stored.revoked_at = now
        stored.replaced_by_jti = new_jti
        self.user_repo.create_refresh_token(
            user_id=user.id,
            jti=new_jti,
            token_hash=hash_token(new_refresh),
            expires_at=new_exp,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        self.db.commit()
        return user, new_access, new_refresh

    def logout_current_session(self, raw_refresh_token: Optional[str]) -> None:
        if not raw_refresh_token:
            return
        try:
            payload = decode_jwt_token(raw_refresh_token, expected_type="refresh")
            jti = payload.get("jti")
            if jti:
                stored = self.user_repo.get_refresh_token_by_jti(jti)
                if stored and stored.revoked_at is None:
                    stored.revoked_at = datetime.now(timezone.utc)
                    self.db.commit()
        except HTTPException:
            return

    def logout_all_sessions(self, user_id: int) -> int:
        revoked_count = self.user_repo.revoke_all_user_sessions(user_id)
        self.db.commit()
        return revoked_count

    def list_sessions(
        self,
        user_id: int,
        current_refresh_token: Optional[str] = None,
    ) -> list[SessionInfoResponse]:
        current_jti: Optional[str] = None
        if current_refresh_token:
            try:
                payload = decode_jwt_token(current_refresh_token, expected_type="refresh")
                current_jti = payload.get("jti")
            except HTTPException:
                current_jti = None

        sessions = self.user_repo.list_active_sessions(user_id)
        return [
            SessionInfoResponse(
                id=s.id,
                jti=s.jti,
                user_agent=s.user_agent,
                ip_address=s.ip_address,
                created_at=s.created_at,
                expires_at=s.expires_at,
                is_current=(s.jti == current_jti),
            )
            for s in sessions
        ]

    def revoke_session(self, user_id: int, session_id: int) -> None:
        revoked = self.user_repo.revoke_session_by_id(user_id, session_id)
        if not revoked:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Active session not found.",
            )
        self.db.commit()

    def confirm_email_token(self, raw_token: str) -> User:
        token_hash = hash_token(raw_token)
        user = self.user_repo.get_by_email_action_token_hash(token_hash)
        if user is None or user.email_action_expires_at is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or expired confirmation token.",
            )

        now = datetime.now(timezone.utc)
        exp = (
            user.email_action_expires_at
            if user.email_action_expires_at.tzinfo is not None
            else user.email_action_expires_at.replace(tzinfo=timezone.utc)
        )
        if exp <= now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Confirmation link has expired.",
            )

        if user.pending_email:
            conflict = self.user_repo.get_by_email(user.pending_email, include_deleted=True)
            if conflict is not None and conflict.id != user.id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This email address is already in use.",
                )
            user.email = user.pending_email
            user.pending_email = None

        user.is_email_verified = True
        user.email_action_token_hash = None
        user.email_action_expires_at = None
        self.db.commit()
        self.db.refresh(user)
        return user
