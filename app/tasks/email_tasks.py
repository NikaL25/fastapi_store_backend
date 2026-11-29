from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import logging
import smtplib

from sqlalchemy import delete, or_

from ..config import settings
from ..database import SessionLocal
from ..models.refresh_token import RefreshToken
from .celery_app import celery_app

logger = logging.getLogger(__name__)


def _deliver_email(to_email: str, subject: str, body: str) -> None:
    if not settings.smtp_host:
        logger.info(
            "[EMAIL NOTIFICATION - LOG MODE] To=%s | Subject=%s | Body=%s",
            to_email,
            subject,
            body,
        )
        return

    msg = EmailMessage()
    msg["From"] = settings.smtp_from_email
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
        if settings.smtp_tls:
            server.starttls()
        if settings.smtp_user and settings.smtp_password:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)


@celery_app.task(name="app.tasks.email_tasks.send_welcome_email_task", ignore_result=True)
def send_welcome_email_task(email: str, full_name: str, verify_url: str) -> None:
    subject = f"Welcome to {settings.app_name} — Confirm your email"
    body = (
        f"Hello {full_name},\n\n"
        f"Thank you for registering at {settings.app_name}.\n"
        f"Please confirm your email address by visiting:\n{verify_url}\n\n"
        f"If you did not create this account, you can safely ignore this message."
    )
    _deliver_email(email, subject, body)


@celery_app.task(name="app.tasks.email_tasks.send_email_change_task", ignore_result=True)
def send_email_change_task(new_email: str, full_name: str, confirm_url: str) -> None:
    subject = f"{settings.app_name} — Confirm your new email address"
    body = (
        f"Hello {full_name},\n\n"
        f"We received a request to update your account email to {new_email}.\n"
        f"Confirm this change within 24 hours by opening:\n{confirm_url}\n"
    )
    _deliver_email(new_email, subject, body)


@celery_app.task(name="app.tasks.email_tasks.send_order_created_email_task", ignore_result=True)
def send_order_created_email_task(
    email: str, full_name: str, order_number: str, total_amount: str, currency: str
) -> None:
    subject = f"{settings.app_name} — Order {order_number} received"
    body = (
        f"Hello {full_name},\n\n"
        f"Your order {order_number} for {total_amount} {currency} has been created.\n"
        f"You can complete payment and track status in your personal account."
    )
    _deliver_email(email, subject, body)


@celery_app.task(name="app.tasks.email_tasks.send_order_status_email_task", ignore_result=True)
def send_order_status_email_task(
    email: str,
    full_name: str,
    order_number: str,
    order_status: str,
    payment_status: str,
) -> None:
    subject = f"{settings.app_name} — Order {order_number} updated ({order_status})"
    body = (
        f"Hello {full_name},\n\n"
        f"Your order {order_number} status is now: {order_status} "
        f"(Payment: {payment_status}).\n"
    )
    _deliver_email(email, subject, body)


@celery_app.task(name="app.tasks.email_tasks.cleanup_expired_tokens_task")
def cleanup_expired_tokens_task() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=1)
    db = SessionLocal()
    try:
        stmt = delete(RefreshToken).where(
            or_(
                RefreshToken.expires_at < cutoff,
                RefreshToken.revoked_at < cutoff,
            )
        )
        result = db.execute(stmt)
        db.commit()
        removed = result.rowcount or 0
        logger.info("Cleaned up %d expired/revoked refresh tokens.", removed)
        return removed
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
