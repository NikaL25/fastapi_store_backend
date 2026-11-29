from __future__ import annotations

from typing import List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from ..models.order import Order, OrderStatus, PaymentStatus
from ..models.user import User


class OrderRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, order_id: int) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(joinedload(Order.items), joinedload(Order.user))
            .where(Order.id == order_id)
        )
        return self.db.scalars(stmt).unique().first()

    def get_by_order_number(self, order_number: str) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(joinedload(Order.items), joinedload(Order.user))
            .where(Order.order_number == order_number)
        )
        return self.db.scalars(stmt).unique().first()

    def get_by_paypal_order_id(self, paypal_order_id: str) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(joinedload(Order.items), joinedload(Order.user))
            .where(Order.paypal_order_id == paypal_order_id)
        )
        return self.db.scalars(stmt).unique().first()

    def get_by_user_idempotency_key(
        self, user_id: int, idempotency_key: str
    ) -> Optional[Order]:
        stmt = (
            select(Order)
            .options(joinedload(Order.items), joinedload(Order.user))
            .where(
                Order.user_id == user_id,
                Order.idempotency_key == idempotency_key,
            )
        )
        return self.db.scalars(stmt).unique().first()

    def list_user_orders(
        self, user_id: int, offset: int = 0, limit: int = 20
    ) -> tuple[List[Order], int]:
        count_stmt = select(func.count(Order.id)).where(Order.user_id == user_id)
        total = int(self.db.scalar(count_stmt) or 0)

        stmt = (
            select(Order)
            .options(joinedload(Order.items))
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
            .offset(offset)
            .limit(limit)
        )
        orders = list(self.db.scalars(stmt).unique().all())
        return orders, total

    def list_all_orders(
        self,
        *,
        status_filter: Optional[OrderStatus] = None,
        payment_status_filter: Optional[PaymentStatus] = None,
        search: Optional[str] = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[List[Order], int]:
        stmt = select(Order).join(User, Order.user_id == User.id).options(
            joinedload(Order.items), joinedload(Order.user)
        )
        count_stmt = select(func.count(Order.id)).join(User, Order.user_id == User.id)

        if status_filter is not None:
            stmt = stmt.where(Order.status == status_filter)
            count_stmt = count_stmt.where(Order.status == status_filter)

        if payment_status_filter is not None:
            stmt = stmt.where(Order.payment_status == payment_status_filter)
            count_stmt = count_stmt.where(Order.payment_status == payment_status_filter)

        if search and search.strip():
            term = f"%{search.strip().lower()}%"
            cond = or_(
                func.lower(Order.order_number).like(term),
                func.lower(User.email).like(term),
                func.lower(User.full_name).like(term),
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        total = int(self.db.scalar(count_stmt) or 0)
        orders = list(
            self.db.scalars(
                stmt.order_by(Order.created_at.desc(), Order.id.desc())
                .offset(offset)
                .limit(limit)
            )
            .unique()
            .all()
        )
        return orders, total
