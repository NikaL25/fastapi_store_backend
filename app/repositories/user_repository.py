from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models.refresh_token import RefreshToken
from ..models.user import User, UserRole


class UserRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, user_id: int, include_deleted: bool = False) -> Optional[User]:
        stmt = select(User).where(User.id == user_id)
        if not include_deleted:
            stmt = stmt.where(User.is_deleted.is_(False))
        return self.db.scalar(stmt)

    def get_by_email(self, email: str, include_deleted: bool = True) -> Optional[User]:
        normalized = email.strip().lower()
        stmt = select(User).where(func.lower(User.email) == normalized)
        if not include_deleted:
            stmt = stmt.where(User.is_deleted.is_(False))
        return self.db.scalar(stmt)

    def get_active_admin(self) -> Optional[User]:
        stmt = select(User).where(
            User.role == UserRole.ADMIN,
            User.is_deleted.is_(False),
        )
        return self.db.scalar(stmt)

    def get_by_email_action_token_hash(self, token_hash: str) -> Optional[User]:
        stmt = select(User).where(
            User.email_action_token_hash == token_hash,
            User.is_deleted.is_(False),
        )
        return self.db.scalar(stmt)

    def list_users(
        self,
        search: Optional[str] = None,
        role: Optional[UserRole] = None,
        include_deleted: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[List[User], int]:
        stmt = select(User)
        count_stmt = select(func.count(User.id))

        if not include_deleted:
            stmt = stmt.where(User.is_deleted.is_(False))
            count_stmt = count_stmt.where(User.is_deleted.is_(False))

        if role is not None:
            stmt = stmt.where(User.role == role)
            count_stmt = count_stmt.where(User.role == role)

        if search and search.strip():
            term = f"%{search.strip().lower()}%"
            cond = or_(
                func.lower(User.email).like(term),
                func.lower(User.full_name).like(term),
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        total = self.db.scalar(count_stmt) or 0
        users = list(
            self.db.scalars(
                stmt.order_by(User.created_at.desc()).offset(offset).limit(limit)
            ).all()
        )
        return users, int(total)

    # ---- Refresh Token Session Management ----

    def create_refresh_token(
        self,
        user_id: int,
        jti: str,
        token_hash: str,
        expires_at: datetime,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> RefreshToken:
        record = RefreshToken(
            user_id=user_id,
            jti=jti,
            token_hash=token_hash,
            expires_at=expires_at,
            user_agent=(user_agent or "")[:500] or None,
            ip_address=(ip_address or "")[:64] or None,
        )
        self.db.add(record)
        return record

    def get_refresh_token_by_jti(self, jti: str) -> Optional[RefreshToken]:
        stmt = select(RefreshToken).where(RefreshToken.jti == jti)
        return self.db.scalar(stmt)

    def list_active_sessions(self, user_id: int) -> List[RefreshToken]:
        now = datetime.now(timezone.utc)
        stmt = (
            select(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .order_by(RefreshToken.created_at.desc())
        )
        return list(self.db.scalars(stmt).all())

    def revoke_all_user_sessions(self, user_id: int) -> int:
        now = datetime.now(timezone.utc)
        active_tokens = self.list_active_sessions(user_id)
        for tok in active_tokens:
            tok.revoked_at = now
        return len(active_tokens)

    def revoke_session_by_id(self, user_id: int, session_id: int) -> bool:
        stmt = select(RefreshToken).where(
            RefreshToken.id == session_id,
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
        tok = self.db.scalar(stmt)
        if tok is None:
            return False
        tok.revoked_at = datetime.now(timezone.utc)
        return True
