from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..models.order import OrderStatus, PaymentStatus
from .common import Money


class OrderItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0, le=999)


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: Optional[List[OrderItemInput]] = Field(
        default=None,
        description="Optional explicit cart items; if omitted, uses authenticated user's DB cart",
    )
    shipping_address: Optional[str] = Field(None, max_length=1000)
    notes: Optional[str] = Field(None, max_length=1000)
    idempotency_key: Optional[str] = Field(None, min_length=6, max_length=64)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: Optional[int] = None
    product_name: str
    product_image_url: Optional[str] = None
    unit_price: Money
    quantity: int
    subtotal: Money


class OrderBuyerSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    is_deleted: bool = False


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_number: str
    user_id: int
    status: OrderStatus
    payment_status: PaymentStatus
    total_amount: Money
    currency: str
    shipping_address: Optional[str] = None
    notes: Optional[str] = None
    paypal_order_id: Optional[str] = None
    paypal_capture_id: Optional[str] = None
    paid_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    items: List[OrderItemResponse] = Field(default_factory=list)
    items_count: int = 0
    user: Optional[OrderBuyerSummary] = None


class OrderListResponse(BaseModel):
    orders: List[OrderResponse]
    total: int
    page: int = 1
    page_size: int = 20
