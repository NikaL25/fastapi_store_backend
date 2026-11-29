from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from .common import Money


class CartItemBase(BaseModel):
    product_id: int = Field(..., gt=0, description="Product ID")
    quantity: int = Field(..., gt=0, le=999, description="Quantity (1..999)")


class CartItemCreate(CartItemBase):
    pass


class CartItemUpdate(BaseModel):
    product_id: int = Field(..., gt=0, description="Product ID")
    quantity: int = Field(..., gt=0, le=999, description="New quantity (1..999)")


class CartItem(BaseModel):
    product_id: int
    name: str = Field(..., description="Product name")
    price: Money = Field(..., description="Product unit price")
    quantity: int = Field(..., description="Quantity in cart")
    subtotal: Money = Field(..., description="Total price for this item (price * quantity)")
    image_url: Optional[str] = Field(None, description="Product image URL")
    stock: int = Field(default=0, description="Available stock")
    is_available: bool = Field(default=True, description="Whether product is available")


class CartResponse(BaseModel):
    items: list[CartItem] = Field(..., description="List of items in cart")
    total: Money = Field(..., description="Total cart price")
    items_count: int = Field(..., description="Total number of items in cart")
