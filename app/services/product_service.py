from __future__ import annotations

from decimal import Decimal
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..core.rate_limit import runtime_store
from ..repositories.category_repository import CategoryRepository
from ..repositories.product_repository import ProductRepository, SortOption
from ..schemas.product import (
    ProductCreate,
    ProductListResponse,
    ProductResponse,
    ProductUpdate,
)
from .category_service import CATALOG_CACHE_PREFIX


class ProductService:
    def __init__(self, db: Session):
        self.product_repository = ProductRepository(db)
        self.category_repository = CategoryRepository(db)

    def get_all_products(
        self,
        *,
        search: Optional[str] = None,
        category_id: Optional[int] = None,
        min_price: Optional[Decimal] = None,
        max_price: Optional[Decimal] = None,
        include_unavailable: bool = False,
        sort_by: SortOption = "newest",
        page: int = 1,
        page_size: int = 100,
    ) -> ProductListResponse:
        is_default_public_query = (
            not search
            and category_id is None
            and min_price is None
            and max_price is None
            and not include_unavailable
            and sort_by == "newest"
            and page == 1
            and page_size == 100
        )
        cache_key = f"{CATALOG_CACHE_PREFIX}products:default"
        if is_default_public_query:
            cached = runtime_store.get_json(cache_key)
            if cached is not None:
                return ProductListResponse.model_validate(cached)

        offset = (page - 1) * page_size
        products, total = self.product_repository.get_all(
            search=search,
            category_id=category_id,
            min_price=min_price,
            max_price=max_price,
            include_unavailable=include_unavailable,
            sort_by=sort_by,
            offset=offset,
            limit=page_size,
        )
        products_response = [ProductResponse.model_validate(prod) for prod in products]
        response = ProductListResponse(
            products=products_response,
            total=total,
            page=page,
            page_size=page_size,
        )
        if is_default_public_query:
            runtime_store.set_json(cache_key, response.model_dump(mode="json"))
        return response

    def get_product_by_id(
        self, product_id: int, include_unavailable: bool = True
    ) -> ProductResponse:
        product = self.product_repository.get_by_id(product_id)
        if not product or (not include_unavailable and not product.is_available):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found",
            )
        return ProductResponse.model_validate(product)

    def get_products_by_category(self, category_id: int) -> ProductListResponse:
        category = self.category_repository.get_by_id(category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found",
            )

        products = self.product_repository.get_by_category(category_id)
        products_response = [ProductResponse.model_validate(prod) for prod in products]
        return ProductListResponse(
            products=products_response,
            total=len(products_response),
            page=1,
            page_size=max(1, len(products_response)),
        )

    def create_product(self, product_data: ProductCreate) -> ProductResponse:
        category = self.category_repository.get_by_id(product_data.category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Category with id {product_data.category_id} does not exist",
            )

        product = self.product_repository.create(product_data)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        return ProductResponse.model_validate(product)

    def update_product(self, product_id: int, data: ProductUpdate) -> ProductResponse:
        product = self.product_repository.get_by_id(product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found",
            )
        if data.category_id is not None and data.category_id != product.category_id:
            category = self.category_repository.get_by_id(data.category_id)
            if not category:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Category with id {data.category_id} does not exist",
                )
        updated = self.product_repository.update(product, data)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        return ProductResponse.model_validate(updated)

    def delete_product(self, product_id: int) -> None:
        product = self.product_repository.get_by_id(product_id)
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found",
            )
        self.product_repository.delete(product)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
