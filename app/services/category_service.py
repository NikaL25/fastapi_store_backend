from __future__ import annotations

from typing import List

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from ..core.rate_limit import runtime_store
from ..repositories.category_repository import CategoryRepository
from ..schemas.category import CategoryCreate, CategoryResponse, CategoryUpdate

CATALOG_CACHE_PREFIX = "catalog:"


class CategoryService:
    def __init__(self, db: Session):
        self.repository = CategoryRepository(db)

    def get_all_categories(self) -> List[CategoryResponse]:
        cache_key = f"{CATALOG_CACHE_PREFIX}categories:all"
        cached = runtime_store.get_json(cache_key)
        if cached is not None:
            return [CategoryResponse.model_validate(item) for item in cached]

        categories = self.repository.get_all()
        result = [CategoryResponse.model_validate(cat) for cat in categories]
        runtime_store.set_json(
            cache_key, [item.model_dump(mode="json") for item in result]
        )
        return result

    def get_category_by_id(self, category_id: int) -> CategoryResponse:
        category = self.repository.get_by_id(category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found",
            )
        return CategoryResponse.model_validate(category)

    def create_category(self, category_data: CategoryCreate) -> CategoryResponse:
        if self.repository.get_by_slug(category_data.slug):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Category slug '{category_data.slug}' already exists",
            )
        if self.repository.get_by_name(category_data.name):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Category name '{category_data.name}' already exists",
            )
        category = self.repository.create(category_data)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        return CategoryResponse.model_validate(category)

    def update_category(self, category_id: int, data: CategoryUpdate) -> CategoryResponse:
        category = self.repository.get_by_id(category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found",
            )
        if data.slug and data.slug != category.slug:
            existing = self.repository.get_by_slug(data.slug)
            if existing and existing.id != category_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Category slug '{data.slug}' already exists",
                )
        if data.name and data.name.lower() != category.name.lower():
            existing_name = self.repository.get_by_name(data.name)
            if existing_name and existing_name.id != category_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Category name '{data.name}' already exists",
                )
        updated = self.repository.update(category, data)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
        return CategoryResponse.model_validate(updated)

    def delete_category(self, category_id: int) -> None:
        category = self.repository.get_by_id(category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Category with id {category_id} not found",
            )
        prod_count = self.repository.count_products(category_id)
        if prod_count > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Cannot delete category '{category.name}' while {prod_count} "
                    "product(s) are assigned to it."
                ),
            )
        self.repository.delete(category)
        runtime_store.invalidate_prefix(CATALOG_CACHE_PREFIX)
