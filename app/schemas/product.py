from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from .category import CategoryResponse
from .common import Money


class ProductBase(BaseModel):
    name: str = Field(..., min_length=2, max_length=200, description="Product name")
    description: Optional[str] = Field(None, max_length=5000, description="Product description")
    price: Decimal = Field(
        ...,
        gt=Decimal("0"),
        max_digits=10,
        decimal_places=2,
        description="Product price (must be greater than 0)",
    )
    category_id: int = Field(..., gt=0, description="Category ID")
    image_url: Optional[str] = Field(None, max_length=500, description="Product image URL")
    stock: int = Field(default=25, ge=0, le=1_000_000, description="Available inventory stock")
    is_available: bool = Field(default=True, description="Whether product is active for sale")


class ProductCreate(ProductBase):
    pass


class ProductUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=200)
    description: Optional[str] = Field(None, max_length=5000)
    price: Optional[Decimal] = Field(None, gt=Decimal("0"), max_digits=10, decimal_places=2)
    category_id: Optional[int] = Field(None, gt=0)
    image_url: Optional[str] = Field(None, max_length=500)
    stock: Optional[int] = Field(None, ge=0, le=1_000_000)
    is_available: Optional[bool] = None


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="Unique product ID")
    name: str
    description: Optional[str] = None
    price: Money
    category_id: int
    image_url: Optional[str] = None
    stock: int = 25
    is_available: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    category: CategoryResponse = Field(..., description="Product category details")


class ProductListResponse(BaseModel):
    products: list[ProductResponse]
    total: int = Field(..., description="Total number of matching products")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1)
