from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import secrets
from typing import Dict, Optional

from fastapi import HTTPException, status
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..config import settings
from ..core.rate_limit import runtime_store
from ..models.audit import AuditLog
from ..models.cart_item import CartItemModel
from ..models.order import Order, OrderItem, OrderStatus, PaymentStatus
from ..models.user import User
from ..repositories.order_repository import OrderRepository
from ..repositories.product_repository import ProductRepository
from ..schemas.order import (
    CreateOrderRequest,
    OrderBuyerSummary,
    OrderItemResponse,
    OrderListResponse,
    OrderResponse,
)
from .cart_service import CartService
from .category_service import CATALOG_CACHE_PREFIX


def format_order_response(order: Order, include_buyer: bool = False) -> OrderResponse:
    items_resp = [OrderItemResponse.model_validate(item) for item in order.items]
    items_count = sum(item.quantity for item in order.items)
    buyer = (
        OrderBuyerSummary.model_validate(order.user)
        if include_buyer and order.user is not None
        else None
    )
    return OrderResponse(
        id=order.id,
        order_number=order.order_number,
        user_id=order.user_id,
        status=order.status,
        payment_status=order.payment_status,
        total_amount=order.total_amount,
        currency=order.currency,
        shipping_address=order.shipping_address,
        notes=order.notes,
        paypal_order_id=order.paypal_order_id,
        paypal_capture_id=order.paypal_capture_id,
        paid_at=order.paid_at,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=items_resp,
        items_count=items_count,
        user=buyer,
    )


class OrderService:
    def __init__(self, db: Session):
        self.db = db
        self.order_repo = OrderRepository(db)
        self.product_repo = ProductRepository(db)
        self.cart_service = CartService(db)

    @staticmethod
    def _generate_order_number() -> str:
        date_part = datetime.now(timezone.utc).strftime("%Y%m%d")
        rand_part = secrets.token_hex(3).upper()
        return f"ORD-{date_part}-{rand_part}"

    def create_order(
        self,
        user: User,
        payload: CreateOrderRequest,
        header_idempotency_key: Optional[str] = None,
    ) -> OrderResponse:
        idem_key = (header_idempotency_key or payload.idempotency_key or "").strip() or None
        if idem_key:
            existing = self.order_repo.get_by_user_idempotency_key(user.id, idem_key)
            if existing is not None:
                return format_order_response(existing)

        # Build requested {product_id: quantity} map strictly without trusting client prices
        requested_quantities: Dict[int, int] = {}
        if payload.items is not None and len(payload.items) > 0:
            for item in payload.items:
                requested_quantities[item.product_id] = (
                    requested_quantities.get(item.product_id, 0) + item.quantity
                )
        else:
            requested_quantities = self.cart_service.get_user_cart_map(user.id)

        if not requested_quantities:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot create an order with an empty cart.",
            )

        try:
            products = self.product_repo.get_multiple_by_ids(
                list(requested_quantities.keys()), for_update=True
            )
            products_by_id = {p.id: p for p in products}

            order_items: list[OrderItem] = []
            total_amount = Decimal("0.00")

            for prod_id, qty in requested_quantities.items():
                product = products_by_id.get(prod_id)
                if product is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Product #{prod_id} no longer exists.",
                    )
                if not product.is_available:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Product '{product.name}' is currently unavailable.",
                    )
                if product.stock < qty:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Insufficient stock for '{product.name}' "
                            f"(requested {qty}, available {product.stock})."
                        ),
                    )

                unit_price = Decimal(str(product.price)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                subtotal = (unit_price * qty).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                # Decrement stock inside the transaction
                product.stock -= qty

                order_items.append(
                    OrderItem(
                        product_id=product.id,
                        product_name=product.name,
                        product_image_url=product.image_url,
                        unit_price=unit_price,
                        quantity=qty,
                        subtotal=subtotal,
                    )
                )
                total_amount += subtotal

            order = Order(
                order_number=self._generate_order_number(),
                user_id=user.id,
                status=OrderStatus.PENDING,
                payment_status=PaymentStatus.PENDING,
                total_amount=total_amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                currency=settings.paypal_currency,
                shipping_address=(payload.shipping_address or "").strip() or None,
                notes=(payload.notes or "").strip() or None,
                idempotency_key=idem_key,
                items=order_items,
            )
            self.db.add(order)
            # Clear persistent user cart within the same transaction
            self.db.execute(delete(CartItemModel).where(CartItemModel.user_id == user.id))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        loaded = self.order_repo.get_by_id(order.id)
        return format_order_response(loaded)  # type: ignore[arg-type]

    def list_my_orders(self, user: User, page: int = 1, page_size: int = 20) -> OrderListResponse:
        offset = (page - 1) * page_size
        orders, total = self.order_repo.list_user_orders(
            user.id, offset=offset, limit=page_size
        )
        return OrderListResponse(
            orders=[format_order_response(o) for o in orders],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_my_order(self, user: User, order_id: int) -> OrderResponse:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )
        return format_order_response(order)

    def cancel_my_order(self, user: User, order_id: int) -> OrderResponse:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )
        if order.status == OrderStatus.CANCELLED:
            return format_order_response(order)
        if order.payment_status == PaymentStatus.PAID or order.status in (
            OrderStatus.PROCESSING,
            OrderStatus.COMPLETED,
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Paid or processed orders cannot be self-cancelled. Please contact support.",
            )

        self._restore_order_stock(order)
        order.status = OrderStatus.CANCELLED
        if order.payment_status == PaymentStatus.PENDING:
            order.payment_status = PaymentStatus.CANCELLED
        self.db.add(
            AuditLog(
                actor_user_id=user.id,
                action="ORDER_CANCELLED_BY_USER",
                entity_type="order",
                entity_id=str(order.id),
            )
        )
        self.db.commit()
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        refreshed = self.order_repo.get_by_id(order.id)
        return format_order_response(refreshed)  # type: ignore[arg-type]

    def reorder_to_cart(self, user: User, order_id: int) -> dict:
        order = self.order_repo.get_by_id(order_id)
        if order is None or order.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found.",
            )

        cart_map = self.cart_service.get_user_cart_map(user.id)
        added = 0
        skipped: list[str] = []

        for item in order.items:
            if item.product_id is None:
                skipped.append(item.product_name)
                continue
            prod = self.product_repo.get_by_id(item.product_id)
            if prod is None or not prod.is_available or prod.stock <= 0:
                skipped.append(item.product_name)
                continue
            target_qty = min(prod.stock, cart_map.get(prod.id, 0) + item.quantity)
            cart_map[prod.id] = target_qty
            added += 1

        saved_map = self.cart_service.save_user_cart_map(user.id, cart_map)
        details = self.cart_service.get_cart_details(saved_map)
        return {
            "cart": saved_map,
            "details": details,
            "added_products": added,
            "skipped_products": skipped,
        }

    def _restore_order_stock(self, order: Order) -> None:
        product_ids = [item.product_id for item in order.items if item.product_id is not None]
        if not product_ids:
            return
        products = self.product_repo.get_multiple_by_ids(product_ids, for_update=True)
        prod_map = {p.id: p for p in products}
        for item in order.items:
            if item.product_id and item.product_id in prod_map:
                prod_map[item.product_id].stock += item.quantity
