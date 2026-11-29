from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, List, Literal, Optional, Union
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = BACKEND_DIR / ".env"
DEV_FALLBACK_JWT_SECRET = "dev-only-change-me-in-production-min-32-bytes-secret-key"


def normalize_database_url(raw_url: str, app_env: str = "development") -> str:
    """
    Normalize database connection URLs for SQLAlchemy 2.0 + psycopg v3 and Neon SSL.
    """
    if not raw_url or not raw_url.strip():
        raise ValueError("DATABASE_URL must not be empty.")

    url = raw_url.strip()

    if url.startswith("sqlite"):
        if app_env == "production":
            raise ValueError(
                "SQLite is strictly forbidden in production. "
                "Configure a valid Neon PostgreSQL DATABASE_URL."
            )
        return url

    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    elif url.startswith("postgresql+psycopg2://"):
        url = "postgresql+psycopg://" + url[len("postgresql+psycopg2://") :]
    elif not url.startswith("postgresql+psycopg://"):
        raise ValueError(
            f"Unsupported database URL scheme in '{url.split(':', 1)[0]}'. "
            "Expected postgresql:// or sqlite:/// (development/testing only)."
        )

    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    local_hosts = {"localhost", "127.0.0.1", "::1", "postgres", "db", "postgresql"}
    is_cloud_host = bool(hostname) and hostname not in local_hosts

    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    # Strip channel_binding if copied from certain Neon snippets only if unsupported,
    # note: psycopg v3 supports channel_binding=require and sslmode=require natively.
    if (is_cloud_host or app_env == "production") and "sslmode" not in query_params:
        query_params["sslmode"] = "require"

    normalized_query = urlencode(query_params)
    return urlunparse(parsed._replace(query=normalized_query))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Core Application
    app_name: str = "FastAPI Shop"
    app_env: Literal["development", "testing", "production"] = "development"
    debug: bool = False
    port: int = 8000

    # Database (Neon PostgreSQL in production; Docker Postgres or SQLite in local dev)
    database_url: str = Field(
        default=f"sqlite:///{(BACKEND_DIR / 'shop.db').as_posix()}",
        description="Primary runtime database URL (use Neon -pooler URL in production)",
    )
    database_url_unpooled: Optional[str] = Field(
        default=None,
        description="Direct unpooled PostgreSQL URL for Alembic migrations on Neon",
    )
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_recycle: int = Field(default=300, ge=30)
    db_pool_timeout: int = Field(default=30, ge=5)
    db_connect_timeout: int = Field(default=10, ge=2)

    # CORS & Frontend URLs
    cors_origins: Annotated[Union[List[str], str], NoDecode] = Field(
        default=[
            "http://localhost:5173",
            "http://localhost:5174",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:5174",
            "http://127.0.0.1:3000",
        ]
    )
    frontend_url: str = "http://localhost:5173"

    # Authentication & JWT Security
    jwt_secret_key: str = DEV_FALLBACK_JWT_SECRET
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=5, le=120)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=30)
    cookie_secure: Optional[bool] = None
    cookie_samesite: Optional[Literal["lax", "strict", "none"]] = None
    cookie_domain: Optional[str] = None

    # Initial Single Administrator Seed
    admin_email: Optional[str] = None
    admin_password: Optional[str] = None
    admin_full_name: str = "Store Administrator"

    # PayPal Sandbox / Live Integration
    paypal_client_id: Optional[str] = None
    paypal_client_secret: Optional[str] = None
    paypal_mode: Literal["sandbox", "live"] = "sandbox"
    paypal_webhook_id: Optional[str] = None
    paypal_currency: str = "USD"

    # Media / Product Image Uploads
    storage_backend: Literal["local", "cloudinary"] = "local"
    cloudinary_cloud_name: Optional[str] = None
    cloudinary_api_key: Optional[str] = None
    cloudinary_api_secret: Optional[str] = None
    max_upload_size_mb: int = Field(default=5, ge=1, le=20)
    static_dir: str = str(BACKEND_DIR / "static")
    images_dir: str = str(BACKEND_DIR / "static" / "images")

    # Redis, Rate Limiting & Celery
    redis_url: Optional[str] = None
    celery_enabled: bool = False
    cache_ttl_seconds: int = Field(default=120, ge=10, le=3600)

    # Optional SMTP Email Notifications
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from_email: str = "noreply@fastapi-shop.local"
    smtp_tls: bool = True

    @field_validator("database_url", mode="before")
    @classmethod
    def handle_blank_dev_database_url(cls, value: Optional[str]) -> str:
        if value is None or not str(value).strip():
            # Allow blank placeholder in local .env during development/testing;
            # production validator below strictly rejects SQLite/missing Postgres URL.
            return ""
        return str(value).strip()

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: Union[str, List[str]]) -> List[str]:
        if isinstance(value, list):
            return [str(origin).strip().rstrip("/") for origin in value if str(origin).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                return [str(item).strip().rstrip("/") for item in parsed if str(item).strip()]
            return [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
        raise ValueError("Invalid CORS_ORIGINS format")

    @model_validator(mode="after")
    def validate_environment_constraints(self) -> "Settings":
        if self.app_env == "production":
            self.debug = False
            if not self.database_url or self.database_url.strip().startswith("sqlite"):
                raise ValueError(
                    "Production configuration error: DATABASE_URL must point to Neon PostgreSQL. "
                    "SQLite fallback is disabled in production."
                )
            if (
                not self.jwt_secret_key
                or self.jwt_secret_key == DEV_FALLBACK_JWT_SECRET
                or len(self.jwt_secret_key) < 32
            ):
                raise ValueError(
                    "Production configuration error: JWT_SECRET_KEY must be a strong secret "
                    "of at least 32 characters."
                )
        elif not self.database_url:
            self.database_url = f"sqlite:///{(BACKEND_DIR / 'shop.db').as_posix()}"

        self.database_url = normalize_database_url(self.database_url, self.app_env)
        if self.database_url_unpooled and self.database_url_unpooled.strip():
            self.database_url_unpooled = normalize_database_url(
                self.database_url_unpooled, self.app_env
            )
        else:
            self.database_url_unpooled = None

        if self.cookie_secure is None:
            self.cookie_secure = self.app_env == "production"
        if self.cookie_samesite is None:
            self.cookie_samesite = "none" if self.app_env == "production" else "lax"

        return self

    @property
    def migration_database_url(self) -> str:
        """
        Direct database URL for Alembic migrations (prefers DATABASE_URL_UNPOOLED on Neon).
        """
        return self.database_url_unpooled or self.database_url

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def paypal_base_url(self) -> str:
        if self.paypal_mode == "live":
            return "https://api-m.paypal.com"
        return "https://api-m.sandbox.paypal.com"


settings = Settings()
