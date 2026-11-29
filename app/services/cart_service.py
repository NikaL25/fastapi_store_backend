from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Optional

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models.cart_item import CartItemModel
from ..models.user import User
from ..repositories.product_repository import ProductRepository
from ..schemas.cart import CartItem, CartItemCreate, CartItemUpdate, CartResponse

MAX_CART_DISTINCT_ITEMS = 100


class CartService:
    def __init__(self, db: Session):
        self.db = db
        self.product_repository = ProductRepository(db)

    # ---- Persistent DB Cart Helpers for Authenticated Users ----

    def get_user_cart_map(self, user_id: int) -> Dict[int, int]:
        rows = self.db.scalars(
            select(CartItemModel).where(CartItemModel.user_id == user_id)
        ).all()
        return {row.product_id: row.quantity for row in rows if row.quantity > 0}

    def save_user_cart_map(self, user_id: int, cart_data: Dict[int, int]) -> Dict[int, int]:
        existing_rows = {
            row.product_id: row
            for row in self.db.scalars(
                select(CartItemModel).where(CartItemModel.user_id == user_id)
            ).all()
        }
        # Remove deleted items
        for prod_id, row in list(existing_rows.items()):
            if prod_id not in cart_data or cart_data[prod_id] <= 0:
                self.db.delete(row)

        # Insert or update active items
        for prod_id, qty in cart_data.items():
            if qty <= 0:
                continue
            if prod_id in existing_rows:
                existing_rows[prod_id].quantity = qty
            else:
                self.db.add(
                    CartItemModel(user_id=user_id, product_id=prod_id, quantity=qty)
                )
        self.db.commit()
        return self.get_user_cart_map(user_id)

    def clear_user_cart(self, user_id: int) -> None:
        self.db.execute(delete(CartItemModel).where(CartItemModel.user_id == user_id))
        self.db.commit()

    def sync_guest_cart(self, user: User, guest_cart: Dict[int, int]) -> CartResponse:
        merged = self.get_user_cart_map(user.id)
        if guest_cart:
            products = self.product_repository.get_multiple_by_ids(list(guest_cart.keys()))
            valid_products = {p.id: p for p in products if p.is_available and p.stock > 0}
            for prod_id, qty in list(guest_cart.items())[:MAX_CART_DISTINCT_ITEMS]:
                if qty <= 0 or prod_id not in valid_products:
                    continue
                prod = valid_products[prod_id]
                combined = min(prod.stock, merged.get(prod_id, 0) + min(qty, 999))
                if combined > 0:
                    merged[prod_id] = combined
            merged = self.save_user_cart_map(user.id, merged)
        return self.get_cart_details(merged)

    # ---- Core Cart Operations ----

    def add_to_cart(
        self,
        cart_data: Dict[int, int],
        item: CartItemCreate,
        user: Optional[User] = None,
    ) -> Dict[int, int]:
        working = self.get_user_cart_map(user.id) if user is not None else dict(cart_data)

        if item.product_id not in working and len(working) >= MAX_CART_DISTINCT_ITEMS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cart cannot contain more than {MAX_CART_DISTINCT_ITEMS} distinct products.",
            )

        product = self.product_repository.get_by_id(item.product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {item.product_id} not found",
            )
        if not getattr(product, "is_available", True):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Product '{product.name}' is currently unavailable",
            )

        current_qty = working.get(item.product_id, 0)
        new_qty = current_qty + item.quantity
        stock = getattr(product, "stock", 25)
        if stock <= 0 or new_qty > stock:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient stock for '{product.name}' (available: {stock})",
            )

        working[item.product_id] = new_qty
        cart_data.clear()
        cart_data.update(working)
        if user is not None:
            return self.save_user_cart_map(user.id, working)
        return working

    def update_cart_item(
        self,
        cart_data: Dict[int, int],
        item: CartItemUpdate,
        user: Optional[User] = None,
    ) -> Dict[int, int]:
        working = self.get_user_cart_map(user.id) if user is not None else dict(cart_data)

        if item.product_id not in working:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {item.product_id} not found in cart",
            )

        product = self.product_repository.get_by_id(item.product_id)
        if not product or not getattr(product, "is_available", True):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Product is no longer available",
            )
        stock = getattr(product, "stock", 25)
        if item.quantity > stock:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient stock for '{product.name}' (available: {stock})",
            )

        working[item.product_id] = item.quantity
        cart_data.clear()
        cart_data.update(working)
        if user is not None:
            return self.save_user_cart_map(user.id, working)
        return working

    def remove_from_cart(
        self,
        cart_data: Dict[int, int],
        product_id: int,
        user: Optional[User] = None,
    ) -> Dict[int, int]:
        working = self.get_user_cart_map(user.id) if user is not None else dict(cart_data)

        if product_id not in working:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found in cart",
            )

        del working[product_id]
        cart_data.clear()
        cart_data.update(working)
        if user is not None:
            return self.save_user_cart_map(user.id, working)
        return working

    def get_cart_details(
        self,
        cart_data: Dict[int, int],
        user: Optional[User] = None,
    ) -> CartResponse:
        effective = self.get_user_cart_map(user.id) if (user is not None and not cart_data) else cart_data
        if not effective:
            return CartResponse(items=[], total=Decimal("0.00"), items_count=0)

        product_ids = list(effective.keys())[:MAX_CART_DISTINCT_ITEMS]
        products = self.product_repository.get_multiple_by_ids(product_ids)
        products_dict = {product.id: product for product in products}

        cart_items: list[CartItem] = []
        total_price = Decimal("0.00")
        total_items = 0

        for product_id, quantity in effective.items():
            if quantity <= 0:
                continue
            product = products_dict.get(product_id)
            if product is not None:
                unit_price = Decimal(str(product.price)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                subtotal = (unit_price * quantity).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                stock = getattr(product, "stock", 25)
                is_available = getattr(product, "is_available", True) and stock > 0

                cart_items.append(
                    CartItem(
                        product_id=product.id,
                        name=product.name,
                        price=unit_price,
                        quantity=quantity,
                        subtotal=subtotal,
                        image_url=product.image_url,
                        stock=stock,
                        is_available=is_available,
                    )
                )
                total_price += subtotal
                total_items += quantity

        return CartResponse(
            items=cart_items,
            total=total_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            items_count=total_items,
        )
