from __future__ import annotations

from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..repositories.product_repository import SortOption
from ..schemas.product import ProductListResponse, ProductResponse
from ..services.product_service import ProductService

router = APIRouter(
    prefix="/api/products",
    tags=["products"],
)


@router.get("", response_model=ProductListResponse, status_code=status.HTTP_200_OK)
def get_products(
    search: Optional[str] = Query(None, max_length=150),
    category_id: Optional[int] = Query(None, gt=0),
    min_price: Optional[Decimal] = Query(None, ge=0),
    max_price: Optional[Decimal] = Query(None, ge=0),
    sort_by: SortOption = Query("newest"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=200),
    db: Session = Depends(get_db),
):
    service = ProductService(db)
    return service.get_all_products(
        search=search,
        category_id=category_id,
        min_price=min_price,
        max_price=max_price,
        include_unavailable=False,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )


@router.get("/{product_id}", response_model=ProductResponse, status_code=status.HTTP_200_OK)
def get_product(product_id: int, db: Session = Depends(get_db)):
    service = ProductService(db)
    return service.get_product_by_id(product_id, include_unavailable=False)


@router.get(
    "/category/{category_id}",
    response_model=ProductListResponse,
    status_code=status.HTTP_200_OK,
)
def get_products_by_category(category_id: int, db: Session = Depends(get_db)):
    service = ProductService(db)
    return service.get_products_by_category(category_id)
