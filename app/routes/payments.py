from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from sqlalchemy.orm import Session

from ..core.dependencies import get_current_user
from ..core.rate_limit import rate_limit_dependency
from ..database import get_db
from ..models.user import User
from ..schemas.order import OrderResponse
from ..schemas.payment import (
    PayPalCaptureRequest,
    PayPalCaptureResponse,
    PayPalConfigResponse,
    PayPalCreateOrderResponse,
)
from ..services.notification_service import dispatch_async_task
from ..services.order_service import format_order_response
from ..services.paypal_service import PayPalService
from ..tasks.email_tasks import send_order_status_email_task

router = APIRouter(prefix="/api/payments/paypal", tags=["payments"])


@router.get("/config", response_model=PayPalConfigResponse, status_code=status.HTTP_200_OK)
def get_paypal_config(db: Session = Depends(get_db)):
    return PayPalService(db).get_public_config()


@router.post(
    "/create-order/{order_id}",
    response_model=PayPalCreateOrderResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("paypal_create", limit=15, window_seconds=60))],
)
def create_paypal_checkout(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return PayPalService(db).create_paypal_order(current_user, order_id)


@router.post(
    "/capture/{order_id}",
    response_model=PayPalCaptureResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit_dependency("paypal_capture", limit=15, window_seconds=60))],
)
def capture_paypal_checkout(
    order_id: int,
    background_tasks: BackgroundTasks,
    payload: Optional[PayPalCaptureRequest] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    supplied_token = payload.paypal_order_id if payload else None
    result = PayPalService(db).capture_paypal_order(
        current_user, order_id, supplied_paypal_order_id=supplied_token
    )
    if not result.already_captured:
        dispatch_async_task(
            background_tasks,
            send_order_status_email_task,
            current_user.email,
            current_user.full_name,
            result.order.order_number,
            result.order.status.value,
            result.order.payment_status.value,
        )
    return result


@router.post(
    "/cancel/{order_id}",
    response_model=OrderResponse,
    status_code=status.HTTP_200_OK,
)
def cancel_paypal_checkout(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = PayPalService(db).mark_payment_cancelled(current_user, order_id)
    return format_order_response(order)


@router.post("/webhook", status_code=status.HTTP_200_OK)
async def paypal_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    return PayPalService(db).verify_and_process_webhook(dict(request.headers), raw_body)
