from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import settings
from .core.exceptions import SecurityHeadersMiddleware, register_exception_handlers
from .database import dispose_engine, engine, get_db, verify_database_connection
from .routes import (
    admin_router,
    auth_router,
    cart_router,
    categories_router,
    orders_router,
    payments_router,
    products_router,
    profile_router,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    verify_database_connection()
    logger.info(
        "FastAPI Shop started (env=%s, db_dialect=%s)",
        settings.app_env,
        engine.dialect.name,
    )
    yield
    dispose_engine()


app = FastAPI(
    title=settings.app_name,
    debug=settings.debug,
    docs_url="/api/docs" if settings.app_env != "production" else None,
    redoc_url="/api/redoc" if settings.app_env != "production" else None,
    lifespan=lifespan,
)

register_exception_handlers(app)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Idempotency-Key"],
)

static_path = Path(settings.static_dir)
Path(settings.images_dir).mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_path)), name="static")

app.include_router(auth_router)
app.include_router(profile_router)
app.include_router(products_router)
app.include_router(categories_router)
app.include_router(cart_router)
app.include_router(orders_router)
app.include_router(payments_router)
app.include_router(admin_router)


@app.get("/")
def root():
    return {
        "message": "Welcome to FastAPI Shop API",
        "environment": settings.app_env,
        "docs": "/api/docs" if settings.app_env != "production" else None,
    }


@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        logger.error("Health check DB failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc

    return {
        "status": "healthy",
        "environment": settings.app_env,
        "database": "connected",
        "dialect": engine.dialect.name,
    }
