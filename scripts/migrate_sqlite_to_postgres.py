"""
Safe, idempotent data migration script: SQLite (backend/shop.db) -> PostgreSQL (Neon / Docker).

Usage (from backend/ directory):
    python -m scripts.migrate_sqlite_to_postgres
    python -m scripts.migrate_sqlite_to_postgres --sqlite-path ./shop.db --default-stock 25
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

# Ensure backend root is importable when executed directly
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import normalize_database_url, settings
from app.models.category import Category
from app.models.product import Product


def parse_sqlite_datetime(raw_value: str | None) -> datetime:
    if not raw_value:
        return datetime.now(timezone.utc)
    dt = datetime.fromisoformat(raw_value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def to_money_decimal(value: float | str | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    target_db_url: str,
    default_stock: int = 25,
) -> dict:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"Source SQLite database not found at: {sqlite_path}")

    normalized_pg_url = normalize_database_url(target_db_url, app_env=settings.app_env)
    if normalized_pg_url.startswith("sqlite"):
        raise ValueError(
            "Target DATABASE_URL points to SQLite! "
            "Set DATABASE_URL (and DATABASE_URL_UNPOOLED) in backend/.env to your Neon PostgreSQL URL first."
        )

    # 1. Read existing categories & products from SQLite (read-only mode!)
    sqlite_uri = f"file:{sqlite_path.resolve().as_posix()}?mode=ro"
    sqlite_conn = sqlite3.connect(sqlite_uri, uri=True)
    sqlite_conn.row_factory = sqlite3.Row
    try:
        cur = sqlite_conn.cursor()
        src_categories = [
            dict(row) for row in cur.execute("SELECT id, name, slug FROM categories ORDER BY id")
        ]
        src_products = [
            dict(row)
            for row in cur.execute(
                "SELECT id, name, description, price, category_id, image_url, created_at "
                "FROM products ORDER BY id"
            )
        ]
    finally:
        sqlite_conn.close()

    print(
        f"[SOURCE SQLite] Loaded {len(src_categories)} categories and {len(src_products)} products "
        f"from {sqlite_path.name} (original SQLite file preserved untouched)."
    )

    # 2. Connect to target PostgreSQL (using NullPool / direct connection)
    pg_engine = create_engine(normalized_pg_url, pool_pre_ping=True)
    inspector = inspect(pg_engine)
    existing_tables = set(inspector.get_table_names())
    required_tables = {"categories", "products", "alembic_version"}
    missing = required_tables - existing_tables
    if missing:
        pg_engine.dispose()
        raise RuntimeError(
            f"Target PostgreSQL is missing tables {sorted(missing)}. "
            "Run 'alembic upgrade head' before importing data."
        )

    inserted_categories = 0
    updated_categories = 0
    inserted_products = 0
    updated_products = 0

    try:
        with Session(pg_engine) as session:
            with session.begin():
                # Pre-migration counts
                pre_cat_count = session.query(Category).count()
                pre_prod_count = session.query(Product).count()

                category_id_map: dict[int, int] = {}

                # Upsert categories idempotently (by id or slug)
                for cat in src_categories:
                    existing_cat = session.get(Category, cat["id"])
                    if existing_cat is None:
                        existing_cat = session.scalar(
                            select(Category).where(Category.slug == cat["slug"])
                        )

                    if existing_cat is None:
                        new_cat = Category(
                            id=cat["id"],
                            name=cat["name"],
                            slug=cat["slug"],
                        )
                        session.add(new_cat)
                        session.flush()
                        category_id_map[cat["id"]] = new_cat.id
                        inserted_categories += 1
                    else:
                        existing_cat.name = cat["name"]
                        existing_cat.slug = cat["slug"]
                        category_id_map[cat["id"]] = existing_cat.id
                        updated_categories += 1

                # Upsert products idempotently (by id or (name, category_id))
                for prod in src_products:
                    mapped_cat_id = category_id_map.get(prod["category_id"], prod["category_id"])
                    price_dec = to_money_decimal(prod["price"])
                    created_dt = parse_sqlite_datetime(prod.get("created_at"))

                    existing_prod = session.get(Product, prod["id"])
                    if existing_prod is None:
                        existing_prod = session.scalar(
                            select(Product).where(
                                Product.name == prod["name"],
                                Product.category_id == mapped_cat_id,
                            )
                        )

                    if existing_prod is None:
                        new_prod = Product(
                            id=prod["id"],
                            name=prod["name"],
                            description=prod["description"],
                            price=price_dec,
                            category_id=mapped_cat_id,
                            image_url=prod["image_url"],
                            stock=default_stock,
                            is_available=True,
                            created_at=created_dt,
                            updated_at=created_dt,
                        )
                        session.add(new_prod)
                        inserted_products += 1
                    else:
                        existing_prod.name = prod["name"]
                        existing_prod.description = prod["description"]
                        existing_prod.price = price_dec
                        existing_prod.category_id = mapped_cat_id
                        existing_prod.image_url = prod["image_url"]
                        updated_products += 1

                session.flush()

                # Synchronize PostgreSQL SERIAL sequences after explicit ID inserts!
                if pg_engine.dialect.name == "postgresql":
                    session.execute(
                        text(
                            "SELECT setval("
                            "pg_get_serial_sequence('categories', 'id'), "
                            "COALESCE((SELECT MAX(id) FROM categories), 1), "
                            "(SELECT COUNT(*) > 0 FROM categories)"
                            ")"
                        )
                    )
                    session.execute(
                        text(
                            "SELECT setval("
                            "pg_get_serial_sequence('products', 'id'), "
                            "COALESCE((SELECT MAX(id) FROM products), 1), "
                            "(SELECT COUNT(*) > 0 FROM products)"
                            ")"
                        )
                    )

            # 3. Post-migration integrity verification
            post_cat_count = session.query(Category).count()
            post_prod_count = session.query(Product).count()
            orphan_products = session.execute(
                text(
                    "SELECT COUNT(*) FROM products p "
                    "LEFT JOIN categories c ON p.category_id = c.id "
                    "WHERE c.id IS NULL"
                )
            ).scalar_one()

            if orphan_products != 0:
                raise RuntimeError(f"Integrity check failed: {orphan_products} orphan products!")
            if post_cat_count < len(src_categories) or post_prod_count < len(src_products):
                raise RuntimeError(
                    "Integrity check failed: PostgreSQL contains fewer rows than source SQLite!"
                )

        summary = {
            "source_categories": len(src_categories),
            "source_products": len(src_products),
            "pre_postgres_categories": pre_cat_count,
            "pre_postgres_products": pre_prod_count,
            "inserted_categories": inserted_categories,
            "updated_categories": updated_categories,
            "inserted_products": inserted_products,
            "updated_products": updated_products,
            "post_postgres_categories": post_cat_count,
            "post_postgres_products": post_prod_count,
            "orphan_products": orphan_products,
        }
        print("\n=== MIGRATION & INTEGRITY VERIFICATION SUMMARY ===")
        for key, val in summary.items():
            print(f"  {key}: {val}")
        print("=== MIGRATION COMPLETED SUCCESSFULLY ===\n")
        return summary
    finally:
        pg_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate SQLite shop.db data to PostgreSQL (Neon).")
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        default=BACKEND_DIR / "shop.db",
        help="Path to source SQLite database file (default: backend/shop.db)",
    )
    parser.add_argument(
        "--default-stock",
        type=int,
        default=25,
        help="Initial stock quantity assigned to newly imported products (default: 25)",
    )
    args = parser.parse_args()

    target_url = settings.migration_database_url
    migrate_sqlite_to_postgres(
        sqlite_path=args.sqlite_path,
        target_db_url=target_url,
        default_stock=args.default_stock,
    )


if __name__ == "__main__":
    main()
