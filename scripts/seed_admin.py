"""
Safe CLI script to provision the single ADMIN account from environment variables.

Usage (from backend/ directory):
    python -m scripts.seed_admin
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.core.security import hash_password, validate_password_strength
from app.database import SessionLocal
from app.models.audit import AuditLog
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository


def seed_single_admin(
    email: str | None = None,
    password: str | None = None,
    full_name: str | None = None,
) -> User:
    admin_email = (email or settings.admin_email or "").strip().lower()
    admin_password = password or settings.admin_password or ""
    admin_name = (full_name or settings.admin_full_name or "Store Administrator").strip()

    if not admin_email or not admin_password:
        raise ValueError(
            "ADMIN_EMAIL and ADMIN_PASSWORD must be set in backend/.env or environment variables."
        )

    validate_password_strength(admin_password)

    db = SessionLocal()
    try:
        repo = UserRepository(db)
        existing_admin = repo.get_active_admin()
        if existing_admin is not None:
            if existing_admin.email.lower() == admin_email:
                print(
                    f"[INFO] Single administrator '{existing_admin.email}' already exists "
                    f"(id={existing_admin.id}). Nothing to change."
                )
                return existing_admin
            raise RuntimeError(
                f"Cannot create second administrator '{admin_email}': "
                f"an active ADMIN already exists ('{existing_admin.email}', id={existing_admin.id})."
            )

        existing_email_user = repo.get_by_email(admin_email, include_deleted=True)
        if existing_email_user is not None:
            raise RuntimeError(
                f"Email '{admin_email}' is already registered as a regular or deleted user. "
                "Use a dedicated ADMIN_EMAIL."
            )

        admin_user = User(
            email=admin_email,
            full_name=admin_name,
            password_hash=hash_password(admin_password),
            role=UserRole.ADMIN,
            is_active=True,
            is_email_verified=True,
        )
        db.add(admin_user)
        db.flush()
        db.add(
            AuditLog(
                actor_user_id=admin_user.id,
                action="ADMIN_SEEDED",
                entity_type="user",
                entity_id=str(admin_user.id),
                details=f"Initial single administrator seeded ({admin_email})",
            )
        )
        db.commit()
        db.refresh(admin_user)
        print(f"[OK] Created single administrator: {admin_user.email} (id={admin_user.id})")
        return admin_user
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    seed_single_admin()
