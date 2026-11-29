from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import subprocess
import sys

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import DEV_FALLBACK_JWT_SECRET, Settings, normalize_database_url
from app.models.category import Category
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.cart import CartItemCreate
from app.services.cart_service import CartService


def test_normalize_neon_urls_and_ssl():
    pooled = "postgresql://neondb_owner:secret@ep-cool-frog-pooler.eu-central-1.aws.neon.tech/neondb"
    normalized = normalize_database_url(pooled, app_env="production")
    assert normalized.startswith("postgresql+psycopg://")
    assert "sslmode=require" in normalized

    legacy_scheme = "postgres://user:pass@ep-cool-frog.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    normalized_direct = normalize_database_url(legacy_scheme, app_env="production")
    assert normalized_direct == (
        "postgresql+psycopg://user:pass@ep-cool-frog.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    )

    local_docker = "postgresql://postgres:postgres@localhost:5432/fastapi_shop"
    normalized_local = normalize_database_url(local_docker, app_env="development")
    assert normalized_local == "postgresql+psycopg://postgres:postgres@localhost:5432/fastapi_shop"


def test_production_forbids_sqlite_and_weak_jwt_secret():
    with pytest.raises(ValueError, match="Neon PostgreSQL"):
        Settings(
            _env_file=None,
            app_env="production",
            database_url="sqlite:///./shop.db",
            jwt_secret_key="a" * 64,
        )

    with pytest.raises(ValueError, match="Neon PostgreSQL"):
        Settings(
            _env_file=None,
            app_env="production",
            database_url="",
            jwt_secret_key="a" * 64,
        )

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql://u:p@ep-x-pooler.eu-central-1.aws.neon.tech/neondb",
            jwt_secret_key=DEV_FALLBACK_JWT_SECRET,
        )


def test_migration_url_prefers_unpooled_direct_connection():
    cfg = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql://u:p@ep-x-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require",
        database_url_unpooled="postgresql://u:p@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require",
        jwt_secret_key="s" * 64,
    )
    assert "-pooler" in cfg.database_url
    assert "-pooler" not in cfg.migration_database_url


def test_alembic_upgrade_and_downgrade_and_single_admin_constraint(tmp_path: Path, monkeypatch):
    test_db_file = tmp_path / "alembic_test.sqlite"
    test_db_url = f"sqlite:///{test_db_file.as_posix()}"

    monkeypatch.setattr("app.config.settings.database_url", test_db_url)
    monkeypatch.setattr("app.config.settings.database_url_unpooled", None)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))

    command.upgrade(alembic_cfg, "head")

    eng = create_engine(test_db_url)
    try:
        tables = set(inspect(eng).get_table_names())
        expected = {
            "alembic_version",
            "categories",
            "products",
            "users",
            "refresh_tokens",
            "cart_items",
            "orders",
            "order_items",
            "payment_webhook_events",
            "audit_logs",
        }
        assert expected.issubset(tables)

        # Verify single active ADMIN partial unique index at DB level
        with Session(eng) as session:
            admin1 = User(
                email="admin1@example.com",
                full_name="Primary Admin",
                password_hash="hashed_pw",
                role=UserRole.ADMIN,
            )
            user1 = User(
                email="user1@example.com",
                full_name="Customer One",
                password_hash="hashed_pw",
                role=UserRole.USER,
            )
            user2 = User(
                email="user2@example.com",
                full_name="Customer Two",
                password_hash="hashed_pw",
                role=UserRole.USER,
            )
            session.add_all([admin1, user1, user2])
            session.commit()

            admin2 = User(
                email="admin2@example.com",
                full_name="Illegal Second Admin",
                password_hash="hashed_pw",
                role=UserRole.ADMIN,
            )
            session.add(admin2)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Verify exact Decimal cart calculations (fixing old round() bug!)
            cat = Category(name="Electronics", slug="electronics")
            session.add(cat)
            session.flush()
            prod1 = Product(
                name="Wireless Headphones",
                price=Decimal("299.99"),
                category_id=cat.id,
                stock=10,
                is_available=True,
            )
            prod2 = Product(
                name="Python Book",
                price=Decimal("45.99"),
                category_id=cat.id,
                stock=5,
                is_available=True,
            )
            session.add_all([prod1, prod2])
            session.commit()

            cart_service = CartService(session)
            cart_map: dict[int, int] = {}
            cart_service.add_to_cart(cart_map, CartItemCreate(product_id=prod1.id, quantity=1))
            cart_service.add_to_cart(cart_map, CartItemCreate(product_id=prod2.id, quantity=2))
            details = cart_service.get_cart_details(cart_map)

            assert details.total == Decimal("391.97")
            assert details.items_count == 3
            dumped = details.model_dump(mode="json")
            assert dumped["total"] == 391.97
    finally:
        eng.dispose()

    # Verify clean downgrade all the way to base
    command.downgrade(alembic_cfg, "base")


def test_alembic_offline_postgresql_sql_generation():
    env = dict(**{k: v for k, v in __import__("os").environ.items()})
    env["APP_ENV"] = "production"
    env["JWT_SECRET_KEY"] = "x" * 64
    env["DATABASE_URL"] = (
        "postgresql://u:p@ep-demo-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    )
    env["DATABASE_URL_UNPOOLED"] = (
        "postgresql://u:p@ep-demo.eu-central-1.aws.neon.tech/neondb?sslmode=require"
    )

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    sql_output = result.stdout
    assert "CREATE TABLE categories" in sql_output
    assert "NUMERIC(10, 2)" in sql_output
    assert "TIMESTAMP WITH TIME ZONE" in sql_output
    assert "CREATE UNIQUE INDEX uq_users_single_active_admin ON users (role) WHERE role = 'ADMIN' AND is_deleted = false" in sql_output
