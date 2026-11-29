from __future__ import annotations

import logging
import time
from typing import Generator

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

logger = logging.getLogger(__name__)

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def build_engine(database_url: str) -> Engine:
    """
    Create a SQLAlchemy 2.0 Engine tailored to PostgreSQL (Neon) or SQLite (dev/test).
    """
    if database_url.startswith("sqlite"):
        if settings.app_env == "production":
            raise RuntimeError(
                "Refusing to initialize SQLite engine in production environment."
            )
        sqlite_engine = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(sqlite_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return sqlite_engine

    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
        pool_timeout=settings.db_pool_timeout,
        connect_args={"connect_timeout": settings.db_connect_timeout},
    )


engine = build_engine(settings.database_url)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


def get_db() -> Generator[Session, None, None]:
    """
    FastAPI dependency providing a scoped SQLAlchemy session with safe rollback on error.
    """
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def verify_database_connection(max_retries: int = 3, base_delay: float = 0.75) -> bool:
    """
    Verify database connectivity with exponential backoff to handle Neon cold-start wakeups.
    """
    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except OperationalError as exc:
            last_error = exc
            logger.warning(
                "Database connection check attempt %d/%d failed: %s",
                attempt,
                max_retries,
                exc,
            )
            if attempt < max_retries:
                time.sleep(base_delay * (2 ** (attempt - 1)))

    logger.error("Database connection unavailable after %d attempts.", max_retries)
    if last_error is not None:
        raise last_error
    return False


def dispose_engine() -> None:
    """
    Cleanly close all pooled connections on application shutdown.
    """
    engine.dispose()


def init_db() -> None:
    """
    Development/Test helper only. Production strictly uses Alembic migrations.
    """
    if settings.app_env == "production":
        raise RuntimeError(
            "Base.metadata.create_all() is disabled in production. Run 'alembic upgrade head'."
        )
    Base.metadata.create_all(bind=engine)
