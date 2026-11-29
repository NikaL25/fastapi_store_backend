from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..core.rate_limit import runtime_store
from ..models.audit import AuditLog
from ..models.category import Category
from ..models.order import Order, OrderItem, OrderStatus, PaymentStatus
from ..models.product import Product
from ..models.user import User, UserRole
from ..repositories.order_repository import OrderRepository
from ..repositories.product_repository import ProductRepository
from ..repositories.user_repository import UserRepository
from ..schemas.admin import (
    AdminUserDetailResponse,
    AdminUserListItem,
    AdminUserListResponse,
    DashboardStatsResponse,
    OrderedProductStat,
    UpdateOrderStatusRequest,
)
from ..schemas.auth import UserPublicResponse
from ..schemas.order import OrderListResponse, OrderResponse
from .category_service import CATALOG_CACHE_PREFIX
from .order_service import format_order_response


class AdminService:
    def __init__(self, db: Session):
        self.db = db
        self.user_repo = UserRepository(db)
        self.order_repo = OrderRepository(db)
        self.product_repo = ProductRepository(db)

    # ---- 6.1 Dashboard ----

    def get_dashboard_stats(self) -> DashboardStatsResponse:
        total_users = int(
            self.db.scalar(
                select(func.count(User.id)).where(User.is_deleted.is_(False))
            )
            or 0
        )
        total_products = int(self.db.scalar(select(func.count(Product.id))) or 0)
        total_categories = int(self.db.scalar(select(func.count(Category.id))) or 0)
        total_orders = int(self.db.scalar(select(func.count(Order.id))) or 0)

        status_rows = self.db.execute(
            select(Order.status, func.count(Order.id)).group_by(Order.status)
        ).all()
        status_counts = {row[0]: int(row[1]) for row in status_rows}

        paid_orders_count = int(
            self.db.scalar(
                select(func.count(Order.id)).where(
                    Order.payment_status == PaymentStatus.PAID
                )
            )
            or 0
        )

        total_orders_amount = Decimal(
            str(
                self.db.scalar(
                    select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
                        Order.status != OrderStatus.CANCELLED
                    )
                )
                or "0.00"
            )
        )
        paid_revenue_amount = Decimal(
            str(
                self.db.scalar(
                    select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
                        Order.payment_status == PaymentStatus.PAID
                    )
                )
                or "0.00"
            )
        )

        recent_users_orm = list(
            self.db.scalars(
                select(User)
                .where(User.is_deleted.is_(False))
                .order_by(User.created_at.desc(), User.id.desc())
                .limit(5)
            ).all()
        )

        recent_orders_orm = list(
            self.db.scalars(
                select(Order)
                .options(joinedload(Order.items), joinedload(Order.user))
                .order_by(Order.created_at.desc(), Order.id.desc())
                .limit(5)
            )
            .unique()
            .all()
        )

        return DashboardStatsResponse(
            total_users=total_users,
            total_products=total_products,
            total_categories=total_categories,
            total_orders=total_orders,
            new_orders_count=status_counts.get(OrderStatus.PENDING, 0),
            processing_orders_count=status_counts.get(OrderStatus.PROCESSING, 0),
            completed_orders_count=status_counts.get(OrderStatus.COMPLETED, 0),
            cancelled_orders_count=status_counts.get(OrderStatus.CANCELLED, 0),
            paid_orders_count=paid_orders_count,
            total_orders_amount=total_orders_amount,
            paid_revenue_amount=paid_revenue_amount,
            recent_users=[UserPublicResponse.model_validate(u) for u in recent_users_orm],
            recent_orders=[
                format_order_response(o, include_buyer=True) for o in recent_orders_orm
            ],
        )

    # ---- 6.2 Users CRM ----

    def list_users(
        self,
        *,
        search: Optional[str] = None,
        role: Optional[UserRole] = None,
        include_deleted: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> AdminUserListResponse:
        offset = (page - 1) * page_size
        users, total = self.user_repo.list_users(
            search=search,
            role=role,
            include_deleted=include_deleted,
            offset=offset,
            limit=page_size,
        )
        if not users:
            return AdminUserListResponse(users=[], total=total, page=page, page_size=page_size)

        user_ids = [u.id for u in users]

        # Batch aggregate order count & spend (zero N+1 queries!)
        order_agg_rows = self.db.execute(
            select(
                Order.user_id,
                func.count(Order.id),
                func.coalesce(
                    func.sum(Order.total_amount).filter(
                        Order.status != OrderStatus.CANCELLED
                    ),
                    Decimal("0.00"),
                ),
            )
            .where(Order.user_id.in_(user_ids))
            .group_by(Order.user_id)
        ).all()
        order_stats_map = {
            int(row[0]): (int(row[1]), Decimal(str(row[2] or "0.00")))
            for row in order_agg_rows
        }

        items_agg_rows = self.db.execute(
            select(
                Order.user_id,
                func.coalesce(func.sum(OrderItem.quantity), 0),
            )
            .join(OrderItem, OrderItem.order_id == Order.id)
            .where(Order.user_id.in_(user_ids), Order.status != OrderStatus.CANCELLED)
            .group_by(Order.user_id)
        ).all()
        items_count_map = {int(row[0]): int(row[1]) for row in items_agg_rows}

        items: list[AdminUserListItem] = []
        for u in users:
            ord_count, spent = order_stats_map.get(u.id, (0, Decimal("0.00")))
            items.append(
                AdminUserListItem(
                    id=u.id,
                    email=u.email,
                    full_name=u.full_name,
                    role=u.role,
                    is_active=u.is_active,
                    is_email_verified=u.is_email_verified,
                    is_deleted=u.is_deleted,
                    created_at=u.created_at,
                    orders_count=ord_count,
                    total_items_ordered=items_count_map.get(u.id, 0),
                    total_spent=spent,
                )
            )

        return AdminUserListResponse(
            users=items, total=total, page=page, page_size=page_size
        )

    def get_user_detail(self, user_id: int) -> AdminUserDetailResponse:
        user = self.user_repo.get_by_id(user_id, include_deleted=True)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found.",
            )

        orders, _ = self.order_repo.list_user_orders(user.id, offset=0, limit=200)
        formatted_orders = [format_order_response(o) for o in orders]

        active_orders = [o for o in orders if o.status != OrderStatus.CANCELLED]
        total_orders_amount = sum(
            (Decimal(str(o.total_amount)) for o in active_orders), Decimal("0.00")
        )
        paid_spent_amount = sum(
            (
                Decimal(str(o.total_amount))
                for o in orders
                if o.payment_status == PaymentStatus.PAID
            ),
            Decimal("0.00"),
        )
        total_items_ordered = sum(
            item.quantity for o in active_orders for item in o.items
        )

        # Aggregate ordered products across user's purchase history
        prod_summary: dict[tuple[Optional[int], str], OrderedProductStat] = {}
        for o in active_orders:
            for item in o.items:
                key = (item.product_id, item.product_name)
                if key not in prod_summary:
                    prod_summary[key] = OrderedProductStat(
                        product_id=item.product_id,
                        product_name=item.product_name,
                        product_image_url=item.product_image_url,
                        total_quantity=item.quantity,
                        total_subtotal=Decimal(str(item.subtotal)),
                    )
                else:
                    existing = prod_summary[key]
                    existing.total_quantity += item.quantity
                    existing.total_subtotal = Decimal(str(existing.total_subtotal)) + Decimal(
                        str(item.subtotal)
                    )

        ordered_products = sorted(
            prod_summary.values(), key=lambda x: x.total_quantity, reverse=True
        )

        return AdminUserDetailResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            is_email_verified=user.is_email_verified,
            is_deleted=user.is_deleted,
            deleted_at=user.deleted_at,
            created_at=user.created_at,
            orders_count=len(orders),
            total_items_ordered=total_items_ordered,
            total_orders_amount=total_orders_amount,
            paid_spent_amount=paid_spent_amount,
            ordered_products=ordered_products,
            orders=formatted_orders,
        )

    def soft_delete_user(
        self,
        admin_actor: User,
        target_user_id: int,
        ip_address: Optional[str] = None,
    ) -> None:
        target = self.user_repo.get_by_id(target_user_id, include_deleted=True)
        if target is None or target.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found or already deleted.",
            )
        if target.role == UserRole.ADMIN or target.id == admin_actor.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The administrator account cannot be deleted.",
            )

        target.is_deleted = True
        target.is_active = False
        target.deleted_at = datetime.now(timezone.utc)
        self.user_repo.revoke_all_user_sessions(target.id)
        self.db.add(
            AuditLog(
                actor_user_id=admin_actor.id,
                action="ADMIN_SOFT_DELETED_USER",
                entity_type="user",
                entity_id=str(target.id),
                details=f"Soft-deleted user {target.email}; order history preserved.",
                ip_address=ip_address,
            )
        )
        self.db.commit()

    # ---- 6.4 Orders CRM ----

    def list_orders(
        self,
        *,
        status_filter: Optional[OrderStatus] = None,
        payment_status_filter: Optional[PaymentStatus] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> OrderListResponse:
        offset = (page - 1) * page_size
        orders, total = self.order_repo.list_all_orders(
            status_filter=status_filter,
            payment_status_filter=payment_status_filter,
            search=search,
            offset=offset,
            limit=page_size,
        )
        return OrderListResponse(
            orders=[format_order_response(o, include_buyer=True) for o in orders],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_order_detail(self, order_id: int) -> OrderResponse:
        order = self.order_repo.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )
        return format_order_response(order, include_buyer=True)

    def update_order_status(
        self,
        admin_actor: User,
        order_id: int,
        payload: UpdateOrderStatusRequest,
        ip_address: Optional[str] = None,
    ) -> tuple[OrderResponse, Optional[User]]:
        order = self.order_repo.get_by_id(order_id)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )

        new_status = payload.status
        old_status = order.status

        if old_status == OrderStatus.CANCELLED and new_status != OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cancelled orders cannot be reopened.",
            )

        if new_status == OrderStatus.COMPLETED and order.payment_status != PaymentStatus.PAID:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot mark an unpaid order as COMPLETED.",
            )

        if new_status == OrderStatus.CANCELLED and old_status != OrderStatus.CANCELLED:
            # Restore reserved inventory when cancelling an uncancelled order
            product_ids = [
                item.product_id for item in order.items if item.product_id is not None
            ]
            if product_ids:
                products = self.product_repo.get_multiple_by_ids(product_ids, for_update=True)
                prod_map = {p.id: p for p in products}
                for item in order.items:
                    if item.product_id and item.product_id in prod_map:
                        prod_map[item.product_id].stock += item.quantity
            if order.payment_status == PaymentStatus.PENDING:
                order.payment_status = PaymentStatus.CANCELLED
            runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)

        order.status = new_status
        self.db.add(
            AuditLog(
                actor_user_id=admin_actor.id,
                action="ADMIN_UPDATED_ORDER_STATUS",
                entity_type="order",
                entity_id=str(order.id),
                details=f"{old_status.value} -> {new_status.value}",
                ip_address=ip_address,
            )
        )
        self.db.commit()
        refreshed = self.order_repo.get_by_id(order.id)
        return format_order_response(refreshed, include_buyer=True), refreshed.user  # type: ignore[union-attr, arg-type]
