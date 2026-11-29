from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..models.order import OrderStatus
from ..models.user import UserRole
from .auth import UserPublicResponse
from .common import Money
from .order import OrderResponse


class DashboardStatsResponse(BaseModel):
    total_users: int
    total_products: int
    total_categories: int
    total_orders: int
    new_orders_count: int
    processing_orders_count: int
    completed_orders_count: int
    cancelled_orders_count: int
    paid_orders_count: int
    total_orders_amount: Money
    paid_revenue_amount: Money
    recent_users: List[UserPublicResponse]
    recent_orders: List[OrderResponse]


class AdminUserListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    is_email_verified: bool
    is_deleted: bool
    created_at: datetime
    orders_count: int = 0
    total_items_ordered: int = 0
    total_spent: Money


class AdminUserListResponse(BaseModel):
    users: List[AdminUserListItem]
    total: int
    page: int = 1
    page_size: int = 20


class OrderedProductStat(BaseModel):
    product_id: Optional[int] = None
    product_name: str
    product_image_url: Optional[str] = None
    total_quantity: int
    total_subtotal: Money


class AdminUserDetailResponse(BaseModel):
    id: int
    email: str
    full_name: str
    role: UserRole
    is_active: bool
    is_email_verified: bool
    is_deleted: bool
    deleted_at: Optional[datetime] = None
    created_at: datetime
    orders_count: int
    total_items_ordered: int
    total_orders_amount: Money
    paid_spent_amount: Money
    ordered_products: List[OrderedProductStat]
    orders: List[OrderResponse]


class UpdateOrderStatusRequest(BaseModel):
    """
    Strictly controls fulfillment status only (PENDING, PROCESSING, COMPLETED, CANCELLED).
    PaymentStatus (PAID) CANNOT be set manually by an administrator without PayPal verification.
    """

    model_config = ConfigDict(extra="forbid")

    status: OrderStatus = Field(..., description="New order fulfillment status")
