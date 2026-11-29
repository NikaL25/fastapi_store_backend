from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, status
from sqlalchemy.orm import Session

from ..core.dependencies import get_current_user
from ..database import get_db
from ..models.user import User
from ..schemas.order import CreateOrderRequest, OrderListResponse, OrderResponse
from ..services.notification_service import dispatch_async_task
from ..services.order_service import OrderService
from ..tasks.email_tasks import send_order_created_email_task

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: CreateOrderRequest,
    background_tasks: BackgroundTasks,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    order = OrderService(db).create_order(
        current_user,
        payload,
        header_idempotency_key=idempotency_key,
    )
    dispatch_async_task(
        background_tasks,
        send_order_created_email_task,
        current_user.email,
        current_user.full_name,
        order.order_number,
        f"{float(order.total_amount):.2f}",
        order.currency,
    )
    return order


@router.get("/my", response_model=OrderListResponse, status_code=status.HTTP_200_OK)
def get_my_orders(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return OrderService(db).list_my_orders(current_user, page=page, page_size=page_size)


@router.get("/my/{order_id}", response_model=OrderResponse, status_code=status.HTTP_200_OK)
def get_my_order_detail(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return OrderService(db).get_my_order(current_user, order_id)


@router.post("/my/{order_id}/cancel", response_model=OrderResponse, status_code=status.HTTP_200_OK)
def cancel_my_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return OrderService(db).cancel_my_order(current_user, order_id)


@router.post("/my/{order_id}/reorder", status_code=status.HTTP_200_OK)
def reorder_past_order(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return OrderService(db).reorder_to_cart(current_user, order_id)
