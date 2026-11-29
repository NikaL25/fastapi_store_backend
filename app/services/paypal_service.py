from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import logging
import time
from typing import Any, Optional

from fastapi import HTTPException, status
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models.audit import AuditLog, PaymentWebhookEvent
from ..models.order import Order, OrderStatus, PaymentStatus
from ..models.user import User
from ..repositories.order_repository import OrderRepository
from ..schemas.payment import (
    PayPalCaptureResponse,
    PayPalConfigResponse,
    PayPalCreateOrderResponse,
)
from .order_service import format_order_response

logger = logging.getLogger(__name__)


class _PayPalTokenCache:
    access_token: Optional[str] = None
    expires_at: float = 0.0


_token_cache = _PayPalTokenCache()


class PayPalService:
    """
    Production-grade integration with PayPal Orders REST API v2 (Sandbox & Live).
    Never trusts client-side payment claims; always verifies server-to-server.
    """

    def __init__(self, db: Session):
        self.db = db
        self.order_repo = OrderRepository(db)

    @staticmethod
    def is_configured() -> bool:
        return bool(
            settings.paypal_client_id
            and settings.paypal_client_id.strip()
            and settings.paypal_client_secret
            and settings.paypal_client_secret.strip()
        )

    def get_public_config(self) -> PayPalConfigResponse:
        return PayPalConfigResponse(
            configured=self.is_configured(),
            mode=settings.paypal_mode,
            currency=settings.paypal_currency,
            client_id=settings.paypal_client_id if self.is_configured() else None,
        )

    def _require_configured(self) -> None:
        if not self.is_configured():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "PayPal Sandbox credentials (PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET) "
                    "are not configured on the server yet."
                ),
            )

    def _get_access_token(self) -> str:
        self._require_configured()
        now = time.monotonic()
        if _token_cache.access_token and now < _token_cache.expires_at - 30:
            return _token_cache.access_token

        url = f"{settings.paypal_base_url}/v1/oauth2/token"
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    url,
                    auth=(settings.paypal_client_id or "", settings.paypal_client_secret or ""),
                    data={"grant_type": "client_credentials"},
                    headers={"Accept": "application/json"},
                )
        except httpx.RequestError as exc:
            logger.error("PayPal OAuth network error: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to reach PayPal API.",
            ) from exc

        if resp.status_code != 200:
            logger.error("PayPal OAuth failed (%d): %s", resp.status_code, resp.text)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to authenticate with PayPal API. Check Sandbox credentials.",
            )

        data = resp.json()
        token = data.get("access_token")
        expires_in = int(data.get("expires_in", 3600))
        if not token:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="PayPal OAuth response missing access_token.",
            )
        _token_cache.access_token = str(token)
        _token_cache.expires_at = now + expires_in
        return _token_cache.access_token

    def create_paypal_order(self, user: User, order_id: int) -> PayPalCreateOrderResponse:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )

        if order.payment_status == PaymentStatus.PAID:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This order has already been paid.",
            )

        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot initiate payment for a cancelled order.",
            )

        access_token = self._get_access_token()
        amount_str = f"{Decimal(str(order.total_amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"
        frontend_base = settings.frontend_url.rstrip("/")

        body = {
            "intent": "CAPTURE",
            "purchase_units": [
                {
                    "reference_id": order.order_number,
                    "custom_id": str(order.id),
                    "description": f"{settings.app_name} Order {order.order_number}",
                    "amount": {
                        "currency_code": order.currency,
                        "value": amount_str,
                    },
                }
            ],
            "payment_source": {
                "paypal": {
                    "experience_context": {
                        "brand_name": settings.app_name,
                        "shipping_preference": "NO_SHIPPING",
                        "user_action": "PAY_NOW",
                        "return_url": f"{frontend_base}/payment/success?order_id={order.id}",
                        "cancel_url": f"{frontend_base}/payment/cancel?order_id={order.id}",
                    }
                }
            },
        }

        request_id = f"create-{order.order_number}-{int(time.time() // 60)}"
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{settings.paypal_base_url}/v2/checkout/orders",
                    json=body,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "PayPal-Request-Id": request_id,
                    },
                )
        except httpx.RequestError as exc:
            logger.error("PayPal create order network error: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to communicate with PayPal Sandbox.",
            ) from exc

        if resp.status_code not in (200, 201):
            logger.error("PayPal create order error (%d): %s", resp.status_code, resp.text)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="PayPal rejected order creation.",
            )

        data = resp.json()
        paypal_order_id = data.get("id")
        if not paypal_order_id:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="PayPal response missing order ID.",
            )

        approve_url: Optional[str] = None
        for link in data.get("links", []):
            if link.get("rel") in ("payer-action", "approve"):
                approve_url = link.get("href")
                break

        order.paypal_order_id = str(paypal_order_id)
        if order.payment_status in (PaymentStatus.CANCELLED, PaymentStatus.FAILED):
            order.payment_status = PaymentStatus.PENDING
        self.db.commit()

        return PayPalCreateOrderResponse(
            order_id=order.id,
            order_number=order.order_number,
            paypal_order_id=str(paypal_order_id),
            status=str(data.get("status", "CREATED")),
            approve_url=approve_url,
        )

    def capture_paypal_order(
        self,
        user: User,
        order_id: int,
        supplied_paypal_order_id: Optional[str] = None,
    ) -> PayPalCaptureResponse:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )

        # Idempotent guard against duplicate capture attempts
        if order.payment_status == PaymentStatus.PAID:
            return PayPalCaptureResponse(
                already_captured=True,
                paypal_order_id=order.paypal_order_id or "",
                paypal_capture_id=order.paypal_capture_id,
                order=format_order_response(order),
            )

        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot capture payment for a cancelled order.",
            )

        if not order.paypal_order_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No PayPal payment has been initiated for this order.",
            )

        if supplied_paypal_order_id and supplied_paypal_order_id != order.paypal_order_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PayPal order token does not match this order.",
            )

        access_token = self._get_access_token()
        try:
            with httpx.Client(timeout=25.0) as client:
                resp = client.post(
                    f"{settings.paypal_base_url}/v2/checkout/orders/{order.paypal_order_id}/capture",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "PayPal-Request-Id": f"capture-{order.paypal_order_id}",
                    },
                )
        except httpx.RequestError as exc:
            logger.error("PayPal capture network error: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Network error while capturing PayPal payment.",
            ) from exc

        if resp.status_code not in (200, 201):
            logger.warning("PayPal capture failed (%d): %s", resp.status_code, resp.text)
            order.payment_status = PaymentStatus.FAILED
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PayPal payment capture was declined or not yet approved by buyer.",
            )

        data = resp.json()
        overall_status = data.get("status")
        purchase_units = data.get("purchase_units") or []
        captures = (
            (purchase_units[0].get("payments") or {}).get("captures") or []
            if purchase_units
            else []
        )

        if overall_status != "COMPLETED" or not captures:
            order.payment_status = PaymentStatus.FAILED
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"PayPal payment was not completed (status={overall_status}).",
            )

        capture = captures[0]
        capture_status = capture.get("status")
        capture_id = capture.get("id")
        amount_obj = capture.get("amount") or {}
        captured_currency = amount_obj.get("currency_code")
        captured_value_raw = amount_obj.get("value", "0.00")

        expected_amount = Decimal(str(order.total_amount)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        captured_amount = Decimal(str(captured_value_raw)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        if capture_status != "COMPLETED":
            order.payment_status = PaymentStatus.FAILED
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"PayPal capture status is '{capture_status}'.",
            )

        if captured_currency != order.currency or captured_amount != expected_amount:
            order.payment_status = PaymentStatus.FAILED
            self.db.add(
                AuditLog(
                    actor_user_id=user.id,
                    action="PAYMENT_AMOUNT_MISMATCH",
                    entity_type="order",
                    entity_id=str(order.id),
                    details=(
                        f"Expected {expected_amount} {order.currency}, "
                        f"got {captured_amount} {captured_currency}"
                    ),
                )
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Captured payment amount or currency did not match order total.",
            )

        payer_email = (data.get("payer") or {}).get("email_address")
        order.payment_status = PaymentStatus.PAID
        if order.status == OrderStatus.PENDING:
            order.status = OrderStatus.PROCESSING
        order.paypal_capture_id = str(capture_id) if capture_id else None
        order.paypal_payer_email = str(payer_email) if payer_email else None
        order.paid_at = datetime.now(timezone.utc)

        self.db.add(
            AuditLog(
                actor_user_id=user.id,
                action="ORDER_PAID_PAYPAL",
                entity_type="order",
                entity_id=str(order.id),
                details=f"paypal_order_id={order.paypal_order_id}, capture_id={capture_id}",
            )
        )
        self.db.commit()
        refreshed = self.order_repo.get_by_id(order.id)
        return PayPalCaptureResponse(
            already_captured=False,
            paypal_order_id=order.paypal_order_id,
            paypal_capture_id=order.paypal_capture_id,
            order=format_order_response(refreshed),  # type: ignore[arg-type]
        )

    def mark_payment_cancelled(self, user: User, order_id: int) -> Order:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )
        if order.payment_status == PaymentStatus.PENDING:
            order.payment_status = PaymentStatus.CANCELLED
            self.db.commit()
            self.db.refresh(order)
        return order

    # ---- Webhook Verification & Processing ----

    def verify_and_process_webhook(
        self, headers: dict[str, str], raw_body: bytes
    ) -> dict[str, Any]:
        if not settings.paypal_webhook_id:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="PAYPAL_WEBHOOK_ID is not configured.",
            )

        try:
            event_payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid webhook JSON payload.",
            ) from exc

        event_id = event_payload.get("id")
        event_type = event_payload.get("event_type", "")
        if not event_id or not event_type:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing webhook event id or type.",
            )

        # Idempotent check before verification/mutation
        already_processed = self.db.scalar(
            select(PaymentWebhookEvent).where(PaymentWebhookEvent.event_id == str(event_id))
        )
        if already_processed is not None:
            return {"status": "duplicate_ignored", "event_id": event_id}

        lower_headers = {k.lower(): v for k, v in headers.items()}
        required_sig_headers = [
            "paypal-auth-algo",
            "paypal-cert-url",
            "paypal-transmission-id",
            "paypal-transmission-sig",
            "paypal-transmission-time",
        ]
        if any(h not in lower_headers for h in required_sig_headers):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing PayPal webhook signature headers.",
            )

        access_token = self._get_access_token()
        verify_payload = {
            "auth_algo": lower_headers["paypal-auth-algo"],
            "cert_url": lower_headers["paypal-cert-url"],
            "transmission_id": lower_headers["paypal-transmission-id"],
            "transmission_sig": lower_headers["paypal-transmission-sig"],
            "transmission_time": lower_headers["paypal-transmission-time"],
            "webhook_id": settings.paypal_webhook_id,
            "webhook_event": event_payload,
        }

        try:
            with httpx.Client(timeout=15.0) as client:
                verify_resp = client.post(
                    f"{settings.paypal_base_url}/v1/notifications/verify-webhook-signature",
                    json=verify_payload,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to verify webhook signature with PayPal.",
            ) from exc

        if (
            verify_resp.status_code != 200
            or verify_resp.json().get("verification_status") != "SUCCESS"
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="PayPal webhook signature verification failed.",
            )

        resource = event_payload.get("resource") or {}
        supplementary = (resource.get("supplementary_data") or {}).get("related_ids") or {}
        paypal_order_id = supplementary.get("order_id")
        custom_id = resource.get("custom_id")

        order: Optional[Order] = None
        if paypal_order_id:
            order = self.order_repo.get_by_paypal_order_id(str(paypal_order_id))
        if order is None and custom_id and str(custom_id).isdigit():
            order = self.order_repo.get_by_id(int(custom_id))

        if order is not None:
            if event_type == "PAYMENT.CAPTURE.COMPLETED":
                amount_obj = resource.get("amount") or {}
                val = Decimal(str(amount_obj.get("value", "0.00"))).quantize(Decimal("0.01"))
                expected = Decimal(str(order.total_amount)).quantize(Decimal("0.01"))
                if amount_obj.get("currency_code") == order.currency and val == expected:
                    order.payment_status = PaymentStatus.PAID
                    if order.status == OrderStatus.PENDING:
                        order.status = OrderStatus.PROCESSING
                    order.paypal_capture_id = str(resource.get("id") or order.paypal_capture_id or "")
                    order.paid_at = order.paid_at or datetime.now(timezone.utc)
            elif event_type in ("PAYMENT.CAPTURE.DENIED", "PAYMENT.CAPTURE.DECLINED"):
                if order.payment_status != PaymentStatus.PAID:
                    order.payment_status = PaymentStatus.FAILED
            elif event_type == "PAYMENT.CAPTURE.REFUNDED":
                order.payment_status = PaymentStatus.REFUNDED

        self.db.add(
            PaymentWebhookEvent(
                event_id=str(event_id),
                event_type=str(event_type),
                resource_id=str(resource.get("id") or ""),
                payload=raw_body.decode("utf-8"),
            )
        )
        self.db.commit()
        return {"status": "processed", "event_id": event_id, "event_type": event_type}
