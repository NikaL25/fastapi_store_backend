from __future__ import annotations

from decimal import Decimal
from typing import List, Literal, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from ..models.product import Product
from ..schemas.product import ProductCreate, ProductUpdate

SortOption = Literal["newest", "price_asc", "price_desc", "name_asc"]


class ProductRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_all(
        self,
        *,
        search: Optional[str] = None,
        category_id: Optional[int] = None,
        min_price: Optional[Decimal] = None,
        max_price: Optional[Decimal] = None,
        include_unavailable: bool = False,
        sort_by: SortOption = "newest",
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[List[Product], int]:
        stmt = select(Product).options(joinedload(Product.category))
        count_stmt = select(func.count(Product.id))

        if not include_unavailable:
            stmt = stmt.where(Product.is_available.is_(True))
            count_stmt = count_stmt.where(Product.is_available.is_(True))

        if category_id is not None:
            stmt = stmt.where(Product.category_id == category_id)
            count_stmt = count_stmt.where(Product.category_id == category_id)

        if search and search.strip():
            term = f"%{search.strip().lower()}%"
            cond = or_(
                func.lower(Product.name).like(term),
                func.lower(func.coalesce(Product.description, "")).like(term),
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        if min_price is not None:
            stmt = stmt.where(Product.price >= min_price)
            count_stmt = count_stmt.where(Product.price >= min_price)

        if max_price is not None:
            stmt = stmt.where(Product.price <= max_price)
            count_stmt = count_stmt.where(Product.price <= max_price)

        if sort_by == "price_asc":
            stmt = stmt.order_by(Product.price.asc(), Product.id.asc())
        elif sort_by == "price_desc":
            stmt = stmt.order_by(Product.price.desc(), Product.id.asc())
        elif sort_by == "name_asc":
            stmt = stmt.order_by(Product.name.asc(), Product.id.asc())
        else:
            stmt = stmt.order_by(Product.created_at.desc(), Product.id.desc())

        total = int(self.db.scalar(count_stmt) or 0)
        products = list(self.db.scalars(stmt.offset(offset).limit(limit)).all())
        return products, total

    def get_by_id(self, product_id: int) -> Optional[Product]:
        stmt = (
            select(Product)
            .options(joinedload(Product.category))
            .where(Product.id == product_id)
        )
        return self.db.scalar(stmt)

    def get_by_category(
        self, category_id: int, include_unavailable: bool = False
    ) -> List[Product]:
        products, _ = self.get_all(
            category_id=category_id,
            include_unavailable=include_unavailable,
            limit=500,
        )
        return products

    def get_multiple_by_ids(
        self, product_ids: List[int], for_update: bool = False
    ) -> List[Product]:
        if not product_ids:
            return []
        stmt = (
            select(Product)
            .options(joinedload(Product.category))
            .where(Product.id.in_(product_ids))
            .order_by(Product.id.asc())
        )
        if for_update and self.db.bind is not None and self.db.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(of=Product)
        return list(self.db.scalars(stmt).all())

    def create(self, product_data: ProductCreate) -> Product:
        db_product = Product(**product_data.model_dump())
        self.db.add(db_product)
        self.db.commit()
        return self.get_by_id(db_product.id)  # type: ignore[return-value]

    def update(self, product: Product, data: ProductUpdate) -> Product:
        updates = data.model_dump(exclude_unset=True)
        for field, value in updates.items():
            setattr(product, field, value)
        self.db.commit()
        return self.get_by_id(product.id)  # type: ignore[return-value]

    def delete(self, product: Product) -> None:
        self.db.delete(product)
        self.db.commit()
