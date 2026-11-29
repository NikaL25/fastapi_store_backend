from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import secrets
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from ..models.audit import AuditLog
from ..models.order import Order, PaymentStatus
from ..models.user import User
from ..repositories.user_repository import UserRepository
from ..schemas.profile import (
    ChangePasswordRequest,
    ProfileSummaryResponse,
    RequestEmailChangeRequest,
    UpdateProfileRequest,
)


class ProfileService:
    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)

    def get_profile_summary(self, user: User) -> ProfileSummaryResponse:
        orders_count = (
            self.db.scalar(select(func.count(Order.id)).where(Order.user_id == user.id)) or 0
        )
        total_spent = self.db.scalar(
            select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
                Order.user_id == user.id,
                Order.payment_status == PaymentStatus.PAID,
            )
        ) or Decimal("0.00")

        return ProfileSummaryResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            is_email_verified=user.is_email_verified,
            pending_email=user.pending_email,
            created_at=user.created_at,
            orders_count=int(orders_count),
            total_spent=Decimal(str(total_spent)),
        )

    def update_profile(self, user: User, payload: UpdateProfileRequest) -> ProfileSummaryResponse:
        user.full_name = payload.full_name
        self.db.commit()
        self.db.refresh(user)
        return self.get_profile_summary(user)

    def request_email_change(
        self,
        user: User,
        payload: RequestEmailChangeRequest,
        ip_address: Optional[str] = None,
    ) -> tuple[User, str]:
        if not verify_password(payload.current_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect.",
            )

        if payload.new_email == user.email.lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New email address is identical to your current email.",
            )

        existing = self.user_repo.get_by_email(payload.new_email, include_deleted=True)
        if existing is not None and existing.id != user.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This email address is already registered.",
            )

        raw_token = secrets.token_urlsafe(32)
        user.pending_email = payload.new_email
        user.email_action_token_hash = hash_token(raw_token)
        user.email_action_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

        self.db.add(
            AuditLog(
                actor_user_id=user.id,
                action="USER_EMAIL_CHANGE_REQUESTED",
                entity_type="user",
                entity_id=str(user.id),
                details=f"Requested change to {payload.new_email}",
                ip_address=ip_address,
            )
        )
        self.db.commit()
        self.db.refresh(user)
        return user, raw_token

    def change_password(
        self,
        user: User,
        payload: ChangePasswordRequest,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> tuple[str, str]:
        if not verify_password(payload.current_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password is incorrect.",
            )

        if verify_password(payload.new_password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New password must be different from the current password.",
            )

        user.password_hash = hash_password(payload.new_password)
        # Revoke all existing sessions and mint a fresh session for current client
        self.user_repo.revoke_all_user_sessions(user.id)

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
                action="USER_PASSWORD_CHANGED",
                entity_type="user",
                entity_id=str(user.id),
                ip_address=ip_address,
            )
        )
        self.db.commit()
        return access_token, refresh_token
